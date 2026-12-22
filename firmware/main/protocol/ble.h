#pragma once

#include <stddef.h>

/** Start the BLE stack and wait for a client. Needs the NVS to be ready */
void init_ble(void);

/**
 * Notify the client of an event, one of the messages in protocol.h, which gets
 * encrypted. Dropped if there is no client. Can be called from any task.
 */
void ble_send_event(const void* message, size_t size);

/** Disconnect the client, if there is one. Can be called from any task */
void ble_disconnect(void);
