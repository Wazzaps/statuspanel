#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "protocol.h"

/**
 * Encryption of the messages, with keys that are only good for a single connection.
 * See protocol.h for how it works.
 */

/** Call once, before anything else */
void session_init(void);

/** Forget the last session and start a new one, which is not usable until it's accepted */
void session_reset(void);

/** The nonce for the client to use in its MSG_HELLO, new on every reset */
const uint8_t* session_nonce(void);

/** Handle the hello of the client. Returns false if it doesn't have the right key */
bool session_accept(const msg_hello_t* hello);

bool session_is_accepted(void);

/**
 * Decrypt a message, `out` needs room for `size - SEALED_OVERHEAD` bytes. Returns
 * false if it's not from the client, was changed on the way, or was already received.
 */
bool session_open(const uint8_t* sealed, size_t size, uint8_t* out);

/**
 * Encrypt a message, `out` needs room for `size + SEALED_OVERHEAD` bytes.
 * Messages must be sent in the same order that they were encrypted in.
 */
bool session_seal(const uint8_t* message, size_t size, uint8_t* out);
