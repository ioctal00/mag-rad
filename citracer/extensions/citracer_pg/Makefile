MODULE_big = citracer_pg
OBJS = \
	src/citracer_pg.o \
	src/config.o \
	src/hooks.o \
	src/fast_instrument.o \
	src/executor_timing.o \
	src/citus_identity.o \
	src/citus_fetch.o \
	src/tcp_info.o \
	src/fdw_network.o \
	src/event.o \
	src/shared_queue.o \
	src/background_worker.o

EXTENSION = citracer_pg
DATA = \
	sql/citracer_pg--0.2.0.sql \
	sql/citracer_pg--0.3.0.sql \
	sql/citracer_pg--0.4.0.sql \
	sql/citracer_pg--0.5.0.sql \
	sql/citracer_pg--0.6.0.sql \
	sql/citracer_pg--0.7.0.sql \
	sql/citracer_pg--0.8.0.sql \
	sql/citracer_pg--0.9.0.sql \
	sql/citracer_pg--0.10.0.sql \
	sql/citracer_pg--0.2.0--0.3.0.sql \
	sql/citracer_pg--0.3.0--0.4.0.sql \
	sql/citracer_pg--0.4.0--0.5.0.sql \
	sql/citracer_pg--0.5.0--0.6.0.sql \
	sql/citracer_pg--0.6.0--0.7.0.sql \
	sql/citracer_pg--0.7.0--0.8.0.sql \
	sql/citracer_pg--0.8.0--0.9.0.sql \
	sql/citracer_pg--0.9.0--0.10.0.sql
PGFILEDESC = "citracer_pg - structured PostgreSQL execution-plan capture"

PG_CPPFLAGS = -I$(srcdir)/include -I$(shell $(PG_CONFIG) --includedir)
SHLIB_LINK += -lpq

PG_CONFIG ?= pg_config
PGXS := $(shell $(PG_CONFIG) --pgxs)
include $(PGXS)
