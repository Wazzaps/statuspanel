#pragma once

#include <stdint.h>

/**
 * The messages exchanged over BLE. Everything is little endian.
 * Keep in sync with client/statuspanel.py, and bump the version on breaking changes.
 *
 * To show an image the computer writes one IMAGE_BEGIN followed by as many
 * IMAGE_DATA as needed to the image characteristic (without response, for speed).
 * The panel answers with one IMAGE_RESULT notification on the event characteristic,
 * either when the image is complete or as soon as something is wrong with it.
 *
 * When there is nothing new to show the computer should write a KEEPALIVE once in a
 * while instead, otherwise the panel marks what's on screen as outdated.
 */
#define PROTOCOL_VERSION 2

/** Enough for a full screen of incompressible data, heatshrink adds at most 1 bit per byte */
#define MAX_IMAGE_SIZE (640 * 1024)

/** Limits the time and memory it takes to prepare a scrollable image, this is about 18 screens */
#define MAX_IMAGE_PIXELS (4 * 1024 * 1024)

/** 8d15d44a-0b4d-4df9-9ff8-a15047170001, and so on. NimBLE wants them backwards */
#define PROTOCOL_UUID(n) \
    BLE_UUID128_DECLARE((n), 0x00, 0x17, 0x47, 0x50, 0xa1, 0xf8, 0x9f, 0xf9, 0x4d, 0x4d, 0x0b, 0x4a, 0xd4, 0x15, 0x8d)

#define SERVICE_UUID    PROTOCOL_UUID(0x01)
#define INFO_CHR_UUID   PROTOCOL_UUID(0x02) // read, info_t
#define IMAGE_CHR_UUID  PROTOCOL_UUID(0x03) // write, IMAGE_BEGIN, IMAGE_DATA and KEEPALIVE
#define EVENT_CHR_UUID  PROTOCOL_UUID(0x04) // notify, IMAGE_RESULT and CLICK

enum {
    MSG_IMAGE_BEGIN  = 0x01,
    MSG_IMAGE_DATA   = 0x02,
    /** Just the type, nothing else */
    MSG_KEEPALIVE    = 0x03,
    MSG_IMAGE_RESULT = 0x81,
    MSG_CLICK        = 0x82,
};

enum {
    /** Window size of 10 bits, lookahead of 9 bits. Must match decompressor.h */
    FORMAT_BGR565_HEATSHRINK_10_9 = 0x01,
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
    uint16_t width;
    uint16_t height;
    uint32_t max_image_size;
    /**
     * The biggest message that fits in a single write on this connection. The computer
     * should know that too, but BlueZ sometimes keeps reporting the value from before
     * the MTU was negotiated, which makes everything a lot slower.
     */
    uint16_t max_write_size;
} info_t;

typedef struct __attribute__((packed)) {
    uint8_t type;
    /** Not 0, that one stands for "no image" */
    uint8_t image_id;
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
    /** Size of the compressed data, and its CRC32 (the zlib one) */
    uint32_t size;
    uint32_t crc;
} msg_image_begin_t;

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
