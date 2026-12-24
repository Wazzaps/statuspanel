#pragma once

#include <stdbool.h>
#include <stdint.h>

/**
 * Fast writing to a framebuffer in PSRAM. Rows are collected in internal memory and
 * copied by the DMA in the background, since the CPU spends most of the frame
 * waiting for the PSRAM when writing to it directly.
 */

/** Call once, from the task that is going to draw */
void framebuffer_init(void);

/**
 * Rotate everything by 180 degrees. Only call between frames, and after reading the last one,
 * since `framebuffer_read` expects the rotation that it was drawn with.
 */
void framebuffer_set_rotated(bool rotated);

/** Start drawing from the top row. Fill exactly LCD_HEIGHT rows, then call `framebuffer_end` */
void framebuffer_begin(uint16_t* framebuffer);

/**
 * Fill the current row from column `start` until before `end`, which must be multiples of 8. `row` has
 * all of the LCD_WIDTH pixels, and must be aligned to 4 bytes.
 */
void framebuffer_put_part(const uint16_t* row, int start, int end);

/** Same, but with 8 bits per pixel which are looked up in a palette of 256 colors */
void framebuffer_put_indexed_part(const uint8_t* row, const uint16_t* palette, int start, int end);

/** Continue to the row below. The current one must be full */
void framebuffer_next_row(void);

/** Wait until everything is really in the framebuffer */
void framebuffer_end(void);

/** Copy a finished framebuffer to an image of the same size */
void framebuffer_read(const uint16_t* framebuffer, uint16_t* pixels);

/**
 * Draw a rectangle on top of a finished framebuffer, so after `framebuffer_end`.
 * It must be fully on screen. Not as fast as the rest, only meant for small ones.
 */
void framebuffer_fill_rect(uint16_t* framebuffer, int x, int y, int width, int height, uint16_t color);
