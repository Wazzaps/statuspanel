#include "session.h"

#include <string.h>
#include <esp_err.h>
#include <esp_random.h>
#include <mbedtls/constant_time.h>
#include <mbedtls/gcm.h>
#include <mbedtls/md.h>

#include "psk.h" // Generated from statuspanel.key by CMake

#define KEY_SIZE 32
#define IV_SIZE 12

_Static_assert(sizeof(PRE_SHARED_KEY) == KEY_SIZE, "the key must be 32 bytes");

typedef struct {
    mbedtls_gcm_context gcm;
    /** Of the last message, the first one is 1 */
    uint32_t counter;
} direction_t;

static uint8_t m_nonce[SESSION_NONCE_SIZE];
static bool m_accepted;
static direction_t m_receive;
static direction_t m_send;

void session_init(void) {
    mbedtls_gcm_init(&m_receive.gcm);
    mbedtls_gcm_init(&m_send.gcm);
}

void session_reset(void) {
    m_accepted = false;
    esp_fill_random(m_nonce, sizeof(m_nonce));
}

const uint8_t* session_nonce(void) {
    return m_nonce;
}

bool session_is_accepted(void) {
    return m_accepted;
}

/** HMAC-SHA256(pre-shared key, label || panel nonce || client nonce) */
static bool derive(const char* label, const uint8_t* client_nonce, uint8_t out[KEY_SIZE]) {
    uint8_t input[16 + 2 * SESSION_NONCE_SIZE];
    size_t label_size = strlen(label);
    assert(label_size <= 16);
    memcpy(input, label, label_size);
    memcpy(input + label_size, m_nonce, SESSION_NONCE_SIZE);
    memcpy(input + label_size + SESSION_NONCE_SIZE, client_nonce, SESSION_NONCE_SIZE);
    return mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), PRE_SHARED_KEY, KEY_SIZE,
        input, label_size + 2 * SESSION_NONCE_SIZE, out) == 0;
}

static bool start_direction(direction_t* direction, const char* label, const uint8_t* client_nonce) {
    uint8_t key[KEY_SIZE];
    direction->counter = 0;
    // Setting another key isn't enough, the hardware accelerated version keeps using
    // values that it calculated from the first one, and all of the tags end up wrong
    mbedtls_gcm_free(&direction->gcm);
    mbedtls_gcm_init(&direction->gcm);
    return derive(label, client_nonce, key) &&
        mbedtls_gcm_setkey(&direction->gcm, MBEDTLS_CIPHER_ID_AES, key, KEY_SIZE * 8) == 0;
}

bool session_accept(const msg_hello_t* hello) {
    uint8_t proof[KEY_SIZE];
    if (m_accepted || hello->type != MSG_HELLO ||
        !derive("hello", hello->nonce, proof) ||
        mbedtls_ct_memcmp(proof, hello->proof, sizeof(proof)) != 0) {
        return false;
    }
    m_accepted = start_direction(&m_receive, "to panel", hello->nonce) &&
        start_direction(&m_send, "to client", hello->nonce);
    return m_accepted;
}

/** Each key is only used for one direction of one connection, so the counter alone is unique */
static void make_iv(uint32_t counter, uint8_t iv[IV_SIZE]) {
    memset(iv, 0, IV_SIZE);
    memcpy(iv, &counter, sizeof(counter));
}

bool session_open(const uint8_t* sealed, size_t size, uint8_t* out) {
    if (!m_accepted || size < SEALED_OVERHEAD) {
        return false;
    }
    uint32_t counter;
    memcpy(&counter, sealed, sizeof(counter));
    // Lost messages leave a gap, but going back means that someone repeats an old one
    if (counter <= m_receive.counter) {
        return false;
    }

    uint8_t iv[IV_SIZE];
    make_iv(counter, iv);
    size_t message_size = size - SEALED_OVERHEAD;
    const uint8_t* data = sealed + sizeof(counter);
    if (mbedtls_gcm_auth_decrypt(&m_receive.gcm, message_size, iv, IV_SIZE, NULL, 0,
            data + message_size, SEALED_TAG_SIZE, data, out) != 0) {
        return false;
    }
    m_receive.counter = counter;
    return true;
}

bool session_seal(const uint8_t* message, size_t size, uint8_t* out) {
    if (!m_accepted || m_send.counter == UINT32_MAX) {
        return false;
    }
    uint32_t counter = ++m_send.counter;
    uint8_t iv[IV_SIZE];
    make_iv(counter, iv);
    memcpy(out, &counter, sizeof(counter));
    uint8_t* data = out + sizeof(counter);
    return mbedtls_gcm_crypt_and_tag(&m_send.gcm, MBEDTLS_GCM_ENCRYPT, size, iv, IV_SIZE, NULL, 0,
        message, data, SEALED_TAG_SIZE, data + size) == 0;
}
