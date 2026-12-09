// ripatch: apply an Apple RIDIFF10 raw-image patch (an installer's payloadv2/image_patches/cryptex-*) with the
// RawImagePatch function of macOS's private /usr/lib/libParallelCompression.dylib, which verifies Apple's digest of the
// output. Runs inside the hosted macOS (recovery has the library in its shared cache).
//
// Usage: ripatch PATCH OUTPUT [INPUT]
//   INPUT empty or absent: the patch is a full replacement (installers); OUTPUT is the rebuilt image (APFS, raw).
// The argument block layout follows blacktop/ipsw pkg/ota/ridiff (reverse engineered: no public header).
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
	int64_t unknown1;
	int64_t unknown2;
	const char *input;
	const char *output;
	const char *patch;
	uint32_t not_cryptex_cache;
	uint32_t threads;	// 0: all physical CPUs
	uint32_t verbose;
} RawImage;

typedef int32_t RawImagePatchFn(RawImage *);

int
main(int argc, char **argv)
{
	if (argc < 3) {
		fprintf(stderr, "usage: %s PATCH OUTPUT [INPUT]\n", argv[0]);
		return 2;
	}
	void *h = dlopen("/usr/lib/libParallelCompression.dylib", RTLD_LAZY);
	if (!h) {
		fprintf(stderr, "dlopen: %s\n", dlerror());
		return 1;
	}
	RawImagePatchFn *fn = (RawImagePatchFn *)dlsym(h, "RawImagePatch");
	if (!fn) {
		fprintf(stderr, "dlsym: %s\n", dlerror());
		return 1;
	}
	RawImage ri;
	memset(&ri, 0, sizeof(ri));
	ri.input = argc > 3 ? argv[3] : "";
	ri.output = argv[2];
	ri.patch = argv[1];
	ri.verbose = 1;
	int32_t r = fn(&ri);
	printf("RawImagePatch returned %d\n", r);
	return r == 0 ? 0 : 1;
}
