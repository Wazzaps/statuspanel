file(GLOB_RECURSE SOURCES "*.c")

idf_component_register(
    SRCS ${SOURCES}
    INCLUDE_DIRS "."
    PRIV_REQUIRES esp_lcd esp_mm esp_timer esp_rom driver bt nvs_flash
)
