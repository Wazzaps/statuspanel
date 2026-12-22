cmake_minimum_required(VERSION 3.16)

if(NOT DEFINED ENV{IDF_PATH})
    message(FATAL_ERROR "IDF_PATH is not set. Build with ../idf.sh, it installs ESP-IDF locally if needed.")
endif()

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(statuspanel)
