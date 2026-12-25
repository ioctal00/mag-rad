#include "postgres.h"

#ifdef __linux__
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <stddef.h>
#include <sys/socket.h>
#include <linux/tcp.h>
#endif

#include "citracer_pg.h"

#ifdef __linux__
static bool remote_port_allowed(uint16 port);
static bool sample_socket(int socket_fd, CitracerTcpSocketSample *sample,
						  uint32 *error_count);
static void sample_sockets(CitracerTcpSocketSample *samples, uint32 *sample_count,
						   uint32 *dropped_count, uint32 *error_count,
						   bool *complete);
static bool socket_identity_matches(const CitracerTcpSocketSample *left,
								const CitracerTcpSocketSample *right);
static int baseline_index_for(const CitracerTcpCapture *capture,
							  const CitracerTcpSocketSample *sample);
#endif

bool
citracer_tcp_sample_socket(int socket_fd, CitracerTcpSocketSample *sample,
						   uint32 *error_count)
{
#ifdef __linux__
	return sample_socket(socket_fd, sample, error_count);
#else
	(void) socket_fd;
	(void) sample;
	if (error_count != NULL)
		(*error_count)++;
	return false;
#endif
}

bool
citracer_tcp_sample_counters_only(int socket_fd,
								  CitracerTcpSocketSample *sample,
								  uint32 *error_count)
{
#ifdef __linux__
	struct tcp_info info;
	socklen_t info_length = sizeof(info);

	if (sample == NULL || !sample->valid)
		return false;
	if (getsockopt(socket_fd, IPPROTO_TCP, TCP_INFO, &info, &info_length) != 0 ||
		info_length < offsetof(struct tcp_info, tcpi_bytes_received) +
			sizeof(info.tcpi_bytes_received))
	{
		if (error_count != NULL)
			(*error_count)++;
		return false;
	}
	sample->bytes_received = info.tcpi_bytes_received;
	sample->bytes_acked = info.tcpi_bytes_acked;
	return true;
#else
	(void) socket_fd;
	(void) sample;
	if (error_count != NULL)
		(*error_count)++;
	return false;
#endif
}

bool
citracer_tcp_received_delta(const CitracerTcpSocketSample *before,
							const CitracerTcpSocketSample *after,
							uint64 *bytes_received)
{
#ifdef __linux__
	if (before == NULL || after == NULL || bytes_received == NULL ||
		!before->valid || !after->valid ||
		!socket_identity_matches(before, after) ||
		after->bytes_received < before->bytes_received)
		return false;
	*bytes_received = after->bytes_received - before->bytes_received;
	return true;
#else
	(void) before;
	(void) after;
	(void) bytes_received;
	return false;
#endif
}

void
citracer_tcp_capture_start(CitracerTcpCapture *capture)
{
	MemSet(capture, 0, sizeof(*capture));
	capture->enabled = true;
#ifdef __linux__
	capture->supported = true;
	sample_sockets(capture->baseline, &capture->baseline_count,
				   &capture->dropped_baseline_sockets,
				   &capture->sample_error_count, &capture->baseline_complete);
#else
	capture->supported = false;
	capture->baseline_complete = false;
#endif
}

void
citracer_tcp_capture_finish(CitracerTcpCapture *capture)
{
#ifdef __linux__
	uint32 final_index;
	bool baseline_matched[CITRACER_MAX_TCP_SOCKETS];

	if (capture == NULL || !capture->enabled || !capture->supported)
		return;
	MemSet(baseline_matched, 0, sizeof(baseline_matched));
	sample_sockets(capture->final, &capture->final_count,
				   &capture->dropped_final_sockets,
				   &capture->sample_error_count, &capture->final_complete);
	for (final_index = 0; final_index < capture->final_count; final_index++)
	{
		const CitracerTcpSocketSample *final_sample = &capture->final[final_index];
		CitracerTcpSocketDelta *delta;
		int baseline_index;

		if (capture->delta_count >= CITRACER_MAX_TCP_SOCKETS)
		{
			capture->dropped_final_sockets++;
			capture->final_complete = false;
			continue;
		}
		delta = &capture->deltas[capture->delta_count];
		baseline_index = baseline_index_for(capture, final_sample);
		delta->socket = *final_sample;
		if (baseline_index >= 0)
		{
			const CitracerTcpSocketSample *baseline = &capture->baseline[baseline_index];

			baseline_matched[baseline_index] = true;
			if (final_sample->bytes_received < baseline->bytes_received ||
				final_sample->bytes_acked < baseline->bytes_acked)
			{
				capture->sample_error_count++;
				capture->final_complete = false;
				continue;
			}
			delta->bytes_received = final_sample->bytes_received - baseline->bytes_received;
			delta->bytes_acked = final_sample->bytes_acked - baseline->bytes_acked;
		}
		else
		{
			delta->opened_during_query = true;
			delta->bytes_received = final_sample->bytes_received;
			delta->bytes_acked = final_sample->bytes_acked;
		}
		if (delta->bytes_received > 0 || delta->bytes_acked > 0)
			capture->delta_count++;
	}
	for (final_index = 0; final_index < capture->baseline_count; final_index++)
	{
		if (!baseline_matched[final_index])
			capture->closed_before_final_sample++;
	}
#else
	(void) capture;
#endif
}

#ifdef __linux__
static const char *cached_ports_source = NULL;
static char cached_ports_copy[128] = "";
static uint16 cached_ports[64];
static uint32 cached_port_count = 0;

static bool
remote_port_allowed(uint16 port)
{
	const char *cursor = citracer_tcp_info_remote_ports;
	uint32 index;

	if (cursor == NULL || cursor[0] == '\0')
		return false;
	if (cached_ports_source != cursor ||
		strcmp(cached_ports_copy, cursor) != 0)
	{
		const char *scan = cursor;

		cached_port_count = 0;
		strlcpy(cached_ports_copy, cursor, sizeof(cached_ports_copy));
		cached_ports_source = cursor;
		while (*scan != '\0' && cached_port_count < lengthof(cached_ports))
		{
			char *end = NULL;
			long value;

			while (*scan == ' ' || *scan == '\t' || *scan == ',')
				scan++;
			if (*scan == '\0')
				break;
			errno = 0;
			value = strtol(scan, &end, 10);
			if (errno == 0 && end != scan && value > 0 && value <= 65535)
				cached_ports[cached_port_count++] = (uint16) value;
			if (end == scan)
			{
				while (*scan != '\0' && *scan != ',')
					scan++;
			}
			else
				scan = end;
		}
	}
	for (index = 0; index < cached_port_count; index++)
	{
		if (cached_ports[index] == port)
			return true;
	}
	return false;
}

static bool
sample_socket(int socket_fd, CitracerTcpSocketSample *sample, uint32 *error_count)
{
	struct sockaddr_storage local_address;
	struct sockaddr_storage remote_address;
	struct tcp_info info;
	socklen_t local_length = sizeof(local_address);
	socklen_t remote_length = sizeof(remote_address);
	socklen_t info_length = sizeof(info);
	const void *local_host;
	const void *remote_host;

	MemSet(sample, 0, sizeof(*sample));
	MemSet(&local_address, 0, sizeof(local_address));
	MemSet(&remote_address, 0, sizeof(remote_address));
	MemSet(&info, 0, sizeof(info));
	if (getsockname(socket_fd, (struct sockaddr *) &local_address, &local_length) != 0)
		return false;
	if (getpeername(socket_fd, (struct sockaddr *) &remote_address, &remote_length) != 0)
		return false;
	if (local_address.ss_family != remote_address.ss_family ||
		(local_address.ss_family != AF_INET && local_address.ss_family != AF_INET6))
		return false;
	if (local_address.ss_family == AF_INET)
	{
		const struct sockaddr_in *local = (const struct sockaddr_in *) &local_address;
		const struct sockaddr_in *remote = (const struct sockaddr_in *) &remote_address;

		local_host = &local->sin_addr;
		remote_host = &remote->sin_addr;
		sample->local_port = ntohs(local->sin_port);
		sample->remote_port = ntohs(remote->sin_port);
	}
	else
	{
		const struct sockaddr_in6 *local = (const struct sockaddr_in6 *) &local_address;
		const struct sockaddr_in6 *remote = (const struct sockaddr_in6 *) &remote_address;

		local_host = &local->sin6_addr;
		remote_host = &remote->sin6_addr;
		sample->local_port = ntohs(local->sin6_port);
		sample->remote_port = ntohs(remote->sin6_port);
	}
	if (!remote_port_allowed(sample->remote_port))
		return false;
	if (inet_ntop(local_address.ss_family, local_host, sample->local_address,
				  sizeof(sample->local_address)) == NULL ||
		inet_ntop(remote_address.ss_family, remote_host, sample->remote_address,
				  sizeof(sample->remote_address)) == NULL)
	{
		(*error_count)++;
		return false;
	}
	if (getsockopt(socket_fd, IPPROTO_TCP, TCP_INFO, &info, &info_length) != 0 ||
		info_length < offsetof(struct tcp_info, tcpi_bytes_received) +
			sizeof(info.tcpi_bytes_received))
	{
		(*error_count)++;
		return false;
	}
	sample->address_family = local_address.ss_family;
	sample->bytes_received = info.tcpi_bytes_received;
	sample->bytes_acked = info.tcpi_bytes_acked;
#ifdef SO_COOKIE
	{
		uint64 cookie = 0;
		socklen_t cookie_length = sizeof(cookie);

		if (getsockopt(socket_fd, SOL_SOCKET, SO_COOKIE, &cookie, &cookie_length) == 0 &&
			cookie_length == sizeof(cookie))
		{
			sample->cookie_observed = true;
			sample->socket_cookie = cookie;
		}
	}
#endif
	sample->valid = true;
	return true;
}

static void
sample_sockets(CitracerTcpSocketSample *samples, uint32 *sample_count,
			   uint32 *dropped_count, uint32 *error_count, bool *complete)
{
	DIR *directory;
	struct dirent *entry;
	int directory_fd;

	*complete = true;
	directory = opendir("/proc/self/fd");
	if (directory == NULL)
	{
		(*error_count)++;
		*complete = false;
		return;
	}
	directory_fd = dirfd(directory);
	while ((entry = readdir(directory)) != NULL)
	{
		char *end = NULL;
		long socket_fd;
		CitracerTcpSocketSample sample;

		errno = 0;
		socket_fd = strtol(entry->d_name, &end, 10);
		if (errno != 0 || end == entry->d_name || *end != '\0' || socket_fd < 0 ||
			socket_fd == directory_fd)
			continue;
		if (!citracer_tcp_sample_socket((int) socket_fd, &sample, error_count))
			continue;
		if (*sample_count >= CITRACER_MAX_TCP_SOCKETS)
		{
			(*dropped_count)++;
			*complete = false;
			continue;
		}
		samples[(*sample_count)++] = sample;
	}
	if (closedir(directory) != 0)
	{
		(*error_count)++;
		*complete = false;
	}
}

static bool
socket_identity_matches(const CitracerTcpSocketSample *left,
						const CitracerTcpSocketSample *right)
{
	if (left->cookie_observed && right->cookie_observed)
		return left->socket_cookie == right->socket_cookie;
	return left->address_family == right->address_family &&
		left->local_port == right->local_port &&
		left->remote_port == right->remote_port &&
		strcmp(left->local_address, right->local_address) == 0 &&
		strcmp(left->remote_address, right->remote_address) == 0;
}

static int
baseline_index_for(const CitracerTcpCapture *capture,
				   const CitracerTcpSocketSample *sample)
{
	uint32 index;

	for (index = 0; index < capture->baseline_count; index++)
	{
		if (socket_identity_matches(&capture->baseline[index], sample))
			return (int) index;
	}
	return -1;
}
#endif
