#pragma once

#include <host/ble_hs.h>

/** Forget about any partially received image, for when the client goes away */
void image_receiver_reset(void);

/** Handle a write to the image characteristic. Only call from the BLE task */
void image_receiver_handle(const struct os_mbuf* message);
