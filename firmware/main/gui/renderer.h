#pragma once

#include "image.h"

/** Start the render task, call this from the main task */
void init_renderer(void);

/**
 * Show a new image, starting from the next frame. Takes ownership of the
 * image, never blocks, and can be called from any task.
 */
void renderer_set_image(image_t* image);

/** The id of the image currently on screen, 0 if there is none */
uint8_t renderer_current_image_id(void);
