// SPDX-License-Identifier: BSD-2-Clause-Patent
// l64hid: keyboard and pointer for the hosted macOS (x86_64), from user space. It creates two IOHIDUserDevices (QEMU's USB
// keyboard and tablet report descriptors, as kexts/XnuInput, which follows DroidVMInput of Droid-VM/macOS-DroidVM) and feeds
// them the host's Linux evdev records {u16 type, u16 code, s32 value}, read with sysctl kern.l64_input (the hosted kernel's
// LINUX64_CALL_INPUT_READ upcall: xnu.ko's input_in file). Keys (EV_KEY below 0x100) go to the keyboard; buttons, absolute
// X/Y (0..32767 across the screen) and the wheel to the tablet; SYN_REPORT ends a frame.
//   l64hid [-v]
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/hid/IOHIDKeys.h>
#include <mach/mach_time.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>

// IOKit/hid/IOHIDUserDevice.h is not in the public SDK; IOKit.framework exports these.
typedef struct __IOHIDUserDevice *IOHIDUserDeviceRef;
extern IOHIDUserDeviceRef IOHIDUserDeviceCreateWithProperties(CFAllocatorRef allocator, CFDictionaryRef properties,
                                                              IOOptionBits options);
extern IOReturn IOHIDUserDeviceHandleReportWithTimeStamp(IOHIDUserDeviceRef device, uint64_t timestamp,
                                                         const uint8_t *report, CFIndex reportLength);

enum { evSyn = 0, evKey = 1, evRel = 2, evAbs = 3, synReport = 0 };
enum { absX = 0x00, absY = 0x01, relWheel = 0x08, btnLeft = 0x110, btnRight = 0x111, btnMiddle = 0x112 };

// usb_kbd_keycode of Linux (drivers/hid/usbhid/usbkbd.c): HID usage -> Linux key code; inverted at start.
static const uint8_t hidToLinux[256] = {
    0,  0,  0,  0, 30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38,
   50, 49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44,  2,  3,
    4,  5,  6,  7,  8,  9, 10, 11, 28,  1, 14, 15, 57, 12, 13, 26,
   27, 43, 43, 39, 40, 41, 51, 52, 53, 58, 59, 60, 61, 62, 63, 64,
   65, 66, 67, 68, 87, 88, 99, 70,119,110,102,104,111,107,109,106,
  105,108,103, 69, 98, 55, 74, 78, 96, 79, 80, 81, 75, 76, 77, 71,
   72, 73, 82, 83, 86,127,116,117,183,184,185,186,187,188,189,190,
  191,192,193,194,134,138,130,132,128,129,131,137,133,135,136,113,
  115,114,  0,  0,  0,121,  0, 89, 93,124, 92, 94, 95,  0,  0,  0,
  122,123, 90, 91, 85,  0,  0,  0,  0,  0,  0,  0,111,  0,  0,  0,
    0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,
    0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,
    0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,
    0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,  0,
   29, 42, 56,125, 97, 54,100,126,164,166,165,163,161,115,114,113,
  150,158,159,128,136,177,178,176,142,152,173,140,
};
static uint8_t linuxToHid[256];

// QEMU hw/input/hid.c / dev-hid.c report descriptors.
static const uint8_t keyboardDescriptor[] = {
  0x05, 0x01, 0x09, 0x06, 0xa1, 0x01,
  0x75, 0x01, 0x95, 0x08, 0x05, 0x07, 0x19, 0xe0, 0x29, 0xe7, 0x15, 0x00, 0x25, 0x01, 0x81, 0x02,
  0x95, 0x01, 0x75, 0x08, 0x81, 0x01,
  0x95, 0x05, 0x75, 0x01, 0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02,
  0x95, 0x01, 0x75, 0x03, 0x91, 0x01,
  0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x26, 0xff, 0x00, 0x05, 0x07, 0x19, 0x00, 0x2a, 0xff, 0x00, 0x81, 0x00,
  0xc0,
};
static const uint8_t tabletDescriptor[] = {
  0x05, 0x01, 0x09, 0x02, 0xa1, 0x01, 0x09, 0x01, 0xa1, 0x00,
  0x05, 0x09, 0x19, 0x01, 0x29, 0x03, 0x15, 0x00, 0x25, 0x01, 0x95, 0x03, 0x75, 0x01, 0x81, 0x02,
  0x95, 0x01, 0x75, 0x05, 0x81, 0x01,
  0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x15, 0x00, 0x26, 0xff, 0x7f, 0x35, 0x00, 0x46, 0xff, 0x7f, 0x75, 0x10, 0x95, 0x02,
  0x81, 0x02,
  0x05, 0x01, 0x09, 0x38, 0x15, 0x81, 0x25, 0x7f, 0x35, 0x00, 0x45, 0x00, 0x75, 0x08, 0x95, 0x01, 0x81, 0x06,
  0xc0, 0xc0,
};

struct event { uint16_t type, code; int32_t value; };

static IOHIDUserDeviceRef keyboard, tablet;
static uint8_t modifiers, keys[6], lastKeyboard[8];
static int32_t px, py, wheel;
static uint8_t buttons, lastTablet[6];
static int firstTablet = 1, verbose;

static void num(CFMutableDictionaryRef d, CFStringRef k, int32_t v)
{
	CFNumberRef n = CFNumberCreate(NULL, kCFNumberSInt32Type, &v);
	CFDictionarySetValue(d, k, n);
	CFRelease(n);
}

static IOHIDUserDeviceRef makeDevice(int isKeyboard)
{
	CFMutableDictionaryRef d = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks,
	                                                     &kCFTypeDictionaryValueCallBacks);
	CFDataRef desc = isKeyboard ? CFDataCreate(NULL, keyboardDescriptor, sizeof(keyboardDescriptor))
	                            : CFDataCreate(NULL, tabletDescriptor, sizeof(tabletDescriptor));
	CFDictionarySetValue(d, CFSTR(kIOHIDReportDescriptorKey), desc);
	CFRelease(desc);
	num(d, CFSTR(kIOHIDVendorIDKey), 0x1209);	// pid.codes' open-source vendor ID
	num(d, CFSTR(kIOHIDProductIDKey), isKeyboard ? 0x5801 : 0x5802);
	num(d, CFSTR(kIOHIDLocationIDKey), isKeyboard ? 0x58550001 : 0x58550002);
	num(d, CFSTR(kIOHIDPrimaryUsagePageKey), 1);
	num(d, CFSTR(kIOHIDPrimaryUsageKey), isKeyboard ? 6 : 2);
	num(d, CFSTR(kIOHIDCountryCodeKey), 0);
	CFDictionarySetValue(d, CFSTR(kIOHIDTransportKey), CFSTR("USB"));
	CFDictionarySetValue(d, CFSTR(kIOHIDManufacturerKey), CFSTR("xnulinux"));
	CFDictionarySetValue(d, CFSTR(kIOHIDProductKey), isKeyboard ? CFSTR("xnulinux Keyboard") : CFSTR("xnulinux Tablet"));
	IOHIDUserDeviceRef dev = IOHIDUserDeviceCreateWithProperties(NULL, d, 0);
	CFRelease(d);
	return dev;
}

static void send(IOHIDUserDeviceRef dev, const uint8_t *r, CFIndex n)
{
	IOReturn e = IOHIDUserDeviceHandleReportWithTimeStamp(dev, mach_absolute_time(), r, n);
	if (e && verbose)
		fprintf(stderr, "l64hid: report failed 0x%x\n", e);
}

static void report(void)
{
	uint8_t k[8] = { modifiers, 0 };
	memcpy(k + 2, keys, sizeof(keys));
	if (memcmp(k, lastKeyboard, sizeof(k))) {
		memcpy(lastKeyboard, k, sizeof(k));
		send(keyboard, k, sizeof(k));
	}
	uint16_t x = px < 0 ? 0 : px > 0x7fff ? 0x7fff : (uint16_t)px;
	uint16_t y = py < 0 ? 0 : py > 0x7fff ? 0x7fff : (uint16_t)py;
	int8_t w = (int8_t)(wheel < -127 ? -127 : wheel > 127 ? 127 : wheel);
	wheel = 0;
	uint8_t t[6] = { buttons, (uint8_t)x, (uint8_t)(x >> 8), (uint8_t)y, (uint8_t)(y >> 8), (uint8_t)w };
	if (firstTablet || w || memcmp(t, lastTablet, sizeof(t))) {
		firstTablet = 0;
		memcpy(lastTablet, t, sizeof(t));
		send(tablet, t, sizeof(t));
	}
}

static void event(const struct event *e)
{
	if (verbose)
		fprintf(stderr, "l64hid: %u %u %d\n", e->type, e->code, e->value);
	if (e->type == evSyn) {
		if (e->code == synReport)
			report();
		return;
	}
	if (e->type == evKey && e->code < 0x100) {
		if (e->value == 2)	// autorepeat: the event system repeats on its own
			return;
		uint8_t usage = linuxToHid[e->code];
		if (usage >= 0xe0) {
			uint8_t mask = (uint8_t)(1 << (usage - 0xe0));
			modifiers = e->value ? modifiers | mask : modifiers & ~mask;
		} else if (usage) {
			for (int i = 0; i < 6; i++)
				if (keys[i] == usage)
					keys[i] = 0;
			for (int i = 0; i < 6 && e->value; i++)
				if (!keys[i]) {
					keys[i] = usage;
					break;
				}
		}
	} else if (e->type == evKey) {
		uint8_t mask = e->code == btnLeft ? 1 : e->code == btnRight ? 2 : e->code == btnMiddle ? 4 : 0;
		buttons = e->value ? buttons | mask : buttons & ~mask;
	} else if (e->type == evAbs) {
		if (e->code == absX)
			px = e->value;
		else if (e->code == absY)
			py = e->value;
	} else if (e->type == evRel && e->code == relWheel) {
		wheel += e->value;
	}
}

int main(int argc, char **argv)
{
	verbose = argc > 1 && !strcmp(argv[1], "-v");
	for (unsigned u = 0; u < 256; u++)
		if (hidToLinux[u] && !linuxToHid[hidToLinux[u]])
			linuxToHid[hidToLinux[u]] = (uint8_t)u;
	for (int tries = 0; !(keyboard && tablet); tries++) {
		if (!keyboard)
			keyboard = makeDevice(1);
		if (!tablet)
			tablet = makeDevice(0);
		if (keyboard && tablet)
			break;
		if (tries == 0 || tries % 30 == 0)
			fprintf(stderr, "l64hid: cannot create the HID devices yet (keyboard %p, tablet %p), retrying\n",
			        (void *)keyboard, (void *)tablet);
		sleep(1);
	}
	fprintf(stderr, "l64hid: keyboard and tablet up, events from kern.l64_input\n");
	struct event ev[64];
	for (;;) {
		size_t len = sizeof(ev);
		if (sysctlbyname("kern.l64_input", ev, &len, NULL, 0) != 0) {
			perror("l64hid: sysctl kern.l64_input");
			sleep(5);
			continue;
		}
		for (size_t i = 0; i + 8 <= len; i += 8)
			event(&ev[i / 8]);
		if (len < sizeof(ev))
			usleep(8000);
	}
}
