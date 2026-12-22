#pragma once

#include <stddef.h>
#include <stdint.h>

/** Forget about any partially received image, for when the client goes away */
void image_receiver_reset(void);

/** Handle a decrypted message from the client. Only call from the BLE task */
void image_receiver_handle(const uint8_t* message, size_t size);
