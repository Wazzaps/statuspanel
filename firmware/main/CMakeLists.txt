file(GLOB_RECURSE SOURCES "*.c")

idf_component_register(
    SRCS ${SOURCES}
    INCLUDE_DIRS "."
    PRIV_REQUIRES esp_lcd esp_mm esp_timer esp_rom driver bt mbedtls nvs_flash
)

if(NOT CMAKE_BUILD_EARLY_EXPANSION)
    # The key is compiled into the firmware, and used by the client directly from the file
    set(PSK_FILE "${CMAKE_CURRENT_SOURCE_DIR}/../../statuspanel.key")
    if(NOT EXISTS "${PSK_FILE}")
        message(FATAL_ERROR "statuspanel.key is missing. Build with ../idf.sh, it creates one.")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${PSK_FILE}")
    file(STRINGS "${PSK_FILE}" PSK_HEX LIMIT_COUNT 1)
    string(LENGTH "${PSK_HEX}" PSK_LENGTH)
    if(NOT PSK_LENGTH EQUAL 64 OR NOT PSK_HEX MATCHES "^[0-9a-fA-F]+$")
        message(FATAL_ERROR "statuspanel.key must have 64 hex digits")
    endif()
    string(REGEX REPLACE "(..)" "0x\\1, " PSK_BYTES "${PSK_HEX}")
    configure_file(psk.h.in "${CMAKE_CURRENT_BINARY_DIR}/psk.h" @ONLY)
    target_include_directories(${COMPONENT_LIB} PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
endif()
