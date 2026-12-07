#include <stddef.h>
#include <stdio.h>

#include <linux/tcp.h>

_Static_assert(
	offsetof(struct tcp_info, tcpi_bytes_received) +
		sizeof(((struct tcp_info *) 0)->tcpi_bytes_received) <=
		sizeof(struct tcp_info),
	"build header does not expose tcpi_bytes_received");
_Static_assert(
	offsetof(struct tcp_info, tcpi_bytes_acked) +
		sizeof(((struct tcp_info *) 0)->tcpi_bytes_acked) <=
		sizeof(struct tcp_info),
	"build header does not expose tcpi_bytes_acked");

int
main(void)
{
	size_t required = offsetof(struct tcp_info, tcpi_bytes_received) +
		sizeof(((struct tcp_info *) 0)->tcpi_bytes_received);

	printf("struct_size=%zu required_size=%zu bytes_received_offset=%zu\n",
		   sizeof(struct tcp_info), required,
		   offsetof(struct tcp_info, tcpi_bytes_received));
	return sizeof(struct tcp_info) >= required ? 0 : 2;
}
