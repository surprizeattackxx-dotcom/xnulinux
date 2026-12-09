/*
 * os/firehose_buffer_private.h for the Linux-hosted x86_64 XNU build: the kernel half of libdispatch's header
 * (libdispatch-1542.100.32 os/firehose_buffer_private.h, APSL; the base SDK does not ship it).
 *
 * The kernel's firehose buffer (libkern/firehose/firehose_buffer.c, built from libdispatch's source) and XNU's
 * log.c/subr_log.c both include this. The buffer is __firehose_buffer_kernel_chunk_count chunks of 4 KiB
 * (bsd/kern/subr_log.c, boot-arg firehose_chunk_count), which logd maps and checks ("Unexpected kernel buffer size").
 */
#ifndef _OS_FIREHOSE_BUFFER_PRIVATE_COMPAT_H
#define _OS_FIREHOSE_BUFFER_PRIVATE_COMPAT_H
#ifndef __FIREHOSE_BUFFER_PRIVATE__
#define __FIREHOSE_BUFFER_PRIVATE__

#include <stdbool.h>
#include <stdint.h>
#include <sys/types.h>
#include <mach/vm_types.h>

#include <firehose/firehose_types_private.h>
#include <firehose/tracepoint_private.h>

__BEGIN_DECLS

#define OS_FIREHOSE_SPI_VERSION 20180226

#define FIREHOSE_BUFFER_LIBTRACE_HEADER_SIZE    2048ul
#define FIREHOSE_BUFFER_KERNEL_MIN_CHUNK_COUNT  16
#define FIREHOSE_BUFFER_KERNEL_MAX_CHUNK_COUNT  64

typedef struct firehose_buffer_range_s {
	uint16_t fbr_offset; // offset from the start of the buffer
	uint16_t fbr_length;
} *firehose_buffer_range_t;

typedef struct firehose_chunk_s *firehose_chunk_t;

// implemented by the kernel (libkern/os/log.c, bsd/kern/subr_log.c)
extern void __firehose_buffer_push_to_logd(firehose_buffer_t fb, bool for_io);
extern void __firehose_critical_region_enter(void);
extern void __firehose_critical_region_leave(void);
extern void __firehose_allocate(vm_offset_t *addr, vm_size_t size);
extern uint8_t __firehose_buffer_kernel_chunk_count;
extern uint8_t __firehose_num_kernel_io_pages;

#define FIREHOSE_BUFFER_KERNEL_DEFAULT_CHUNK_COUNT FIREHOSE_BUFFER_KERNEL_MIN_CHUNK_COUNT
#define FIREHOSE_BUFFER_KERNEL_DEFAULT_IO_PAGES    8

#define FIREHOSE_BUFFER_KERNEL_CHUNK_COUNT __firehose_buffer_kernel_chunk_count
#define FIREHOSE_BUFFER_CHUNK_PREALLOCATED_COUNT (__firehose_buffer_kernel_chunk_count - 1) // the first chunk is the header

// exported for the kernel (libkern/firehose/firehose_buffer.c)
firehose_tracepoint_t
__firehose_buffer_tracepoint_reserve(uint64_t stamp, firehose_stream_t stream,
    uint16_t pubsize, uint16_t privsize, uint8_t **privptr);

void
__firehose_buffer_tracepoint_flush(firehose_tracepoint_t vat,
    firehose_tracepoint_id_u vatid);

firehose_buffer_t
__firehose_buffer_create(size_t *size);

bool
__firehose_merge_updates(firehose_push_reply_t update);

int
__firehose_kernel_configuration_valid(uint8_t chunk_count, uint8_t io_pages);

__END_DECLS

#endif /* __FIREHOSE_BUFFER_PRIVATE__ */
#endif /* _OS_FIREHOSE_BUFFER_PRIVATE_COMPAT_H */
