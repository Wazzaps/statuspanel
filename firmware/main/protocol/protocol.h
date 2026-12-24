#pragma once

#include <stdint.h>

/**
 * The messages exchanged over BLE. Everything is little endian.
 * Keep in sync with client/statuspanel.py, and bump the version on breaking changes.
 *
 * Everything is encrypted, using a key that both sides know in advance (statuspanel.key):
 * - The computer reads the info, subscribes to the events, and writes a HELLO. That one has a proof
 *   that it knows the key, which is HMAC-SHA256(key, "hello" || panel nonce || client nonce).
 * - The panel answers with a WELCOME event, already encrypted. From here on every message is, in both
 *   directions, using AES-256-GCM. The keys are made like the proof, but with "to panel" and "to client".
 * - An encrypted message is a 32bit counter, the encrypted data, and the 16 byte tag. The counter goes up
 *   with every message in that direction, and followed by 8 zeros it's also the IV.
 *
 * To show an image the computer writes one IMAGE_BEGIN followed by as many
 * IMAGE_DATA as needed to the image characteristic (without response, for speed).
 * The panel answers with one IMAGE_RESULT notification on the event characteristic,
 * either when the image is complete or as soon as something is wrong with it.
 *
 * When there is nothing new to show the computer should write a KEEPALIVE once in a
 * while instead, otherwise the panel marks what's on screen as outdated.
 */
#define PROTOCOL_VERSION 11

#define SESSION_NONCE_SIZE 16
#define SEALED_TAG_SIZE 16
#define SEALED_OVERHEAD (sizeof(uint32_t) + SEALED_TAG_SIZE)

/** Enough for a full screen of incompressible data, heatshrink adds at most 1 bit per byte */
#define MAX_IMAGE_SIZE (640 * 1024)

/** Limits the time and memory it takes to prepare a scrollable image, this is about 18 screens */
#define MAX_IMAGE_PIXELS (4 * 1024 * 1024)

/** 8d15d44a-0b4d-4df9-9ff8-a15047170001, and so on. NimBLE wants them backwards */
#define PROTOCOL_UUID(n) \
    BLE_UUID128_DECLARE((n), 0x00, 0x17, 0x47, 0x50, 0xa1, 0xf8, 0x9f, 0xf9, 0x4d, 0x4d, 0x0b, 0x4a, 0xd4, 0x15, 0x8d)

#define SERVICE_UUID    PROTOCOL_UUID(0x01)
#define INFO_CHR_UUID   PROTOCOL_UUID(0x02) // read, info_t, not encrypted
#define IMAGE_CHR_UUID  PROTOCOL_UUID(0x03) // write, HELLO, IMAGE_BEGIN, IMAGE_DATA, KEEPALIVE and ROTATE
#define EVENT_CHR_UUID  PROTOCOL_UUID(0x04) // notify, WELCOME, IMAGE_RESULT, CLICK, DRAG and PULL

enum {
    MSG_IMAGE_BEGIN  = 0x01,
    MSG_IMAGE_DATA   = 0x02,
    /** Just the type, nothing else */
    MSG_KEEPALIVE    = 0x03,
    MSG_HELLO        = 0x04,
    /** Stays like that until another one, also for the next clients. It starts without a rotation */
    MSG_ROTATE       = 0x05,
    MSG_IMAGE_RESULT = 0x81,
    MSG_CLICK        = 0x82,
    MSG_WELCOME      = 0x83,
    /** The panel was touched, but it wasn't a click. Sent when the finger is lifted, scrolling is already done */
    MSG_DRAG         = 0x84,
    /** Sent instead of DRAG when an IMAGE_TO_PULL was pulled, once the finger is lifted */
    MSG_PULL         = 0x85,
};

enum {
    // Both are compressed by heatshrink with a window size of 10 bits and
    // a lookahead of 9 bits, which must match decompressor.h

    /** 16 bits per pixel, blue in the top 5 bits, green in the middle 6 and red in the low 5 */
    FORMAT_BGR565  = 0x01,
    /** 8 bits per pixel. Before the compressed data there's an indexed_header_t and then its cycles */
    FORMAT_INDEXED = 0x02,
};

enum {
    RESULT_OK          = 0x00,
    RESULT_BAD_REQUEST = 0x01,
    RESULT_NO_MEMORY   = 0x02,
    /** Some of the data never arrived, just try again */
    RESULT_DATA_LOST   = 0x03,
    RESULT_BAD_CRC     = 0x04,
};

typedef struct __attribute__((packed)) {
    uint8_t version;
    /**
     * The biggest message that fits in a single write on this connection. The computer
     * should know that too, but BlueZ sometimes keeps reporting the value from before
     * the MTU was negotiated, which makes everything a lot slower.
     */
    uint16_t max_write_size;
    /** Different on every connection */
    uint8_t nonce[SESSION_NONCE_SIZE];
} info_t;

/** The only message that's not encrypted */
typedef struct __attribute__((packed)) {
    uint8_t type;
    uint8_t nonce[SESSION_NONCE_SIZE];
    uint8_t proof[32];
} msg_hello_t;

typedef struct __attribute__((packed)) {
    uint8_t type;
    uint16_t width;
    uint16_t height;
    uint32_t max_image_size;
} msg_welcome_t;

typedef struct __attribute__((packed)) {
    uint8_t type;
    /** 1 to rotate the whole screen by 180 degrees, together with the touch. 0 to go back */
    uint8_t rotated;
} msg_rotate_t;

/** What to do with an image once it's received */
enum {
    IMAGE_SHOW          = 0x00,
    /** Show it, and allow to pull down the IMAGE_TO_PULL over it */
    IMAGE_SHOW_PULLABLE = 0x01,
    /**
     * Keep it, in place of the last one like this. When it's pulled down from the top of the screen it follows
     * the finger, and then it's shown as if it was sent without a transition. After that another one is needed.
     */
    IMAGE_TO_PULL       = 0x02,
};

/** How a new image replaces the last one. These are wipes with a soft edge, which is what moves */
enum {
    TRANSITION_NONE  = 0x00,
    TRANSITION_DOWN  = 0x01,
    TRANSITION_LEFT  = 0x02,
    TRANSITION_RIGHT = 0x03,
    TRANSITION_UP    = 0x04,
};

typedef struct __attribute__((packed)) {
    uint8_t type;
    /** Not 0, that one stands for "no image" */
    uint8_t image_id;
    uint8_t role;
    uint8_t format;
    uint16_t width;
    /** When it's taller than the screen it can be scrolled, the panel does that by itself */
    uint16_t height;
    /** This many rows at the top stay in place while the rest scrolls under them */
    uint16_t header_height;
    /**
     * Which page this is, any number. The scroll position is kept when the new
     * image has the same one as the last, otherwise it goes back to the top.
     */
    uint8_t view;
    /** Color for the parts of the screen that the image doesn't cover, same format as the pixels */
    uint16_t background;
    /**
     * The duration is in milliseconds. If another image comes before the end: one without a transition
     * and with the same view just takes the place of the new image, with another view it's shown right away.
     */
    uint8_t transition;
    uint16_t transition_duration;
    /** Whether to blur during the transition. It's smoother without, and then the blur grows back at the end */
    uint8_t transition_blur;
    /**
     * Whether to stop showing it after 60 seconds without a new image or KEEPALIVE. The screen is then the same as
     * before the first image, and if there's still a connection it's closed, so that the client starts over.
     */
    uint8_t autolock;
    /** Size of the compressed data, and its CRC32 (the zlib one) */
    uint32_t size;
    uint32_t crc;
} msg_image_begin_t;

/**
 * Animates a part of the palette: over the period every color moves through all of the entries and
 * back to its own, with smooth steps in between. The panel does that by itself, and the position
 * only depends on its clock, so sending another image with the same cycle doesn't make it jump.
 */
typedef struct __attribute__((packed)) {
    uint8_t start;
    uint8_t count;
    /** In milliseconds. Colors go to higher entries, or to lower ones if it's negative */
    int32_t period;
} palette_cycle_t;

typedef struct __attribute__((packed)) {
    /** Red, green, blue */
    uint8_t palette[256][3];
    /** How much darker to make every palette entry, from 0 to 32. That's after the blur, so its details stay sharp */
    uint8_t shade[256];
    /** Mixed over the image at the end, so it's not blurred. How much depends on the palette entry, from 0 to 32 */
    uint8_t overlay_color[3];
    uint8_t overlay_opacity[256];
    /**
     * Rows from `blur_start` until before `blur_end` are blurred. It gets bigger on the way down, from a
     * single pixel to the given size, which is up to 8. A size of 1 doesn't blur in that direction.
     */
    uint16_t blur_start;
    uint16_t blur_end;
    uint8_t blur_width;
    uint8_t blur_height;
    uint8_t cycle_count;
    palette_cycle_t cycles[];
} indexed_header_t;

typedef struct __attribute__((packed)) {
    uint8_t type;
    uint8_t image_id;
    /** Where this data goes, used to notice lost packets */
    uint32_t offset;
    uint8_t data[];
} msg_image_data_t;

typedef struct __attribute__((packed)) {
    uint8_t type;
    uint8_t image_id;
    uint8_t result;
} msg_image_result_t;

typedef struct __attribute__((packed)) {
    uint8_t type;
    /** The image that was on screen when the finger went down */
    uint8_t image_id;
    /** Position in the image, so scrolling is already taken into account */
    uint16_t x;
    uint16_t y;
} msg_click_t;

typedef struct __attribute__((packed)) {
    uint8_t type;
    /** The image that was on screen when the finger went down */
    uint8_t image_id;
    /** Positions on the screen, not in the image */
    uint16_t start_x;
    uint16_t start_y;
    uint16_t end_x;
    uint16_t end_y;
} msg_drag_t;

/** Any image that started to be sent before the panel opened this one is dropped, even if its result is OK */
typedef struct __attribute__((packed)) {
    uint8_t type;
    /** Of the image that was pulled */
    uint8_t image_id;
    /** 1 if it's shown now, 0 if it went back up */
    uint8_t opened;
} msg_pull_t;
