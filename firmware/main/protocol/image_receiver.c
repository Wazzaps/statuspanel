#include "image_receiver.h"

#include <string.h>
#include <esp_log.h>
#include <esp_rom_crc.h>

#include "ble.h"
#include "drivers/lcd_panel.h"
#include "gui/renderer.h"
#include "protocol.h"

#define TAG "receiver"

/** The image being received, NULL if there is none */
static image_t* m_image = NULL;
static size_t m_received = 0;
static uint32_t m_expected_crc = 0;

void image_receiver_reset(void) {
    image_free(m_image);
    m_image = NULL;
}

static void send_result(uint8_t image_id, uint8_t result) {
    if (result != RESULT_OK) {
        ESP_LOGW(TAG, "image %u failed: %u", image_id, result);
    }
    msg_image_result_t message = {
        .type = MSG_IMAGE_RESULT,
        .image_id = image_id,
        .result = result,
    };
    ble_send_event(&message, sizeof(message));
}

static void handle_begin(const uint8_t* message, size_t size) {
    image_receiver_reset();

    msg_image_begin_t begin = {0};
    memcpy(&begin, message, size < sizeof(begin) ? size : sizeof(begin));
    if (size < sizeof(begin) ||
        (begin.format != FORMAT_BGR565 && begin.format != FORMAT_INDEXED) ||
        begin.image_id == 0 || begin.width == 0 || begin.height == 0 ||
        (uint32_t)begin.width * begin.height > MAX_IMAGE_PIXELS ||
        begin.header_height > LCD_HEIGHT || begin.transition > TRANSITION_UP || begin.role > IMAGE_TO_PULL || begin.size == 0 || begin.size > MAX_IMAGE_SIZE) {
        send_result(begin.image_id, RESULT_BAD_REQUEST);
        return;
    }

    m_image = image_alloc(begin.size);
    if (m_image == NULL) {
        send_result(begin.image_id, RESULT_NO_MEMORY);
        return;
    }
    m_image->id = begin.image_id;
    m_image->role = begin.role;
    m_image->open_count = renderer_get_open_count();
    m_image->format = begin.format;
    m_image->width = begin.width;
    m_image->height = begin.height;
    m_image->header_height = begin.header_height;
    m_image->view = begin.view;
    m_image->background = begin.background;
    m_image->transition = begin.transition;
    m_image->transition_duration = begin.transition_duration;
    m_image->transition_blur = begin.transition_blur != 0;
    m_image->autolock = begin.autolock != 0;
    m_expected_crc = begin.crc;
    m_received = 0;
}

static void handle_data(const uint8_t* message, size_t size) {
    msg_image_data_t header;
    if (size < sizeof(header)) {
        return;
    }
    memcpy(&header, message, sizeof(header));
    if (m_image == NULL || header.image_id != m_image->id) {
        // Leftovers of an image that already failed, the client was told about it
        return;
    }

    size -= sizeof(header);
    if (header.offset != m_received || size > m_image->size - m_received) {
        image_receiver_reset();
        send_result(header.image_id, RESULT_DATA_LOST);
        return;
    }
    memcpy(m_image->data + m_received, message + sizeof(header), size);
    m_received += size;

    if (m_received == m_image->size) {
        if (esp_rom_crc32_le(0, m_image->data, m_image->size) != m_expected_crc) {
            image_receiver_reset();
            send_result(header.image_id, RESULT_BAD_CRC);
            return;
        }
        if (!image_parse(m_image)) {
            image_receiver_reset();
            send_result(header.image_id, RESULT_BAD_REQUEST);
            return;
        }
        if (!image_prepare(m_image)) {
            image_receiver_reset();
            send_result(header.image_id, RESULT_NO_MEMORY);
            return;
        }
        renderer_set_image(m_image);
        m_image = NULL;
        send_result(header.image_id, RESULT_OK);
    }
}

static void handle_rotate(const uint8_t* message, size_t size) {
    msg_rotate_t rotate;
    if (size < sizeof(rotate)) {
        return;
    }
    memcpy(&rotate, message, sizeof(rotate));
    renderer_set_rotated(rotate.rotated != 0);
}

void image_receiver_handle(const uint8_t* message, size_t size) {
    if (size == 0) {
        return;
    }
    switch (message[0]) {
        case MSG_IMAGE_BEGIN: handle_begin(message, size); break;
        case MSG_IMAGE_DATA: handle_data(message, size); break;
        case MSG_KEEPALIVE: renderer_keepalive(); break;
        case MSG_ROTATE: handle_rotate(message, size); break;
        default: ESP_LOGW(TAG, "unknown message type %u", message[0]); break;
    }
}
