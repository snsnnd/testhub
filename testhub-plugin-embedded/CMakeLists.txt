cmake_minimum_required(VERSION 3.16)
project(testhub_embedded_stack LANGUAGES C CXX)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if(MSVC)
    add_compile_options(/W4 /utf-8 /EHsc)
    add_compile_definitions(_WIN32_WINNT=0x0601 _CRT_SECURE_NO_WARNINGS WIN32_LEAN_AND_MEAN NOMINMAX)
else()
    add_compile_options(-Wall -Wextra -Wpedantic)
endif()

find_package(Threads REQUIRED)

set(SYS_NET_LIBS "")
if(WIN32)
    set(SYS_NET_LIBS ws2_32)
endif()

# ---- Layer 0: Shared protocol header (INTERFACE) ----
add_library(emb_proto INTERFACE)
target_include_directories(emb_proto INTERFACE "${CMAKE_CURRENT_SOURCE_DIR}/protocol")

# ---- Minimal Embedded Firmware Core (portable C11, zero OS dependency) ----
add_library(emb_agent STATIC
    firmware/src/emb_agent.c
)
target_include_directories(emb_agent PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/firmware/include"
)
target_link_libraries(emb_agent PUBLIC emb_proto)

# ---- Firmware TCP Simulator (hosts emb_agent on a TCP port) ----
add_executable(emb_firmware_sim
    firmware/sim/main.cpp
)
target_link_libraries(emb_firmware_sim PRIVATE emb_agent Threads::Threads ${SYS_NET_LIBS})

# ---- C++17 4-Layer Gateway Core Library ----
add_library(gw_core STATIC
    gateway/src/transport_tcp.cpp
    gateway/src/framer.cpp
    gateway/src/session.cpp
    gateway/src/security.cpp
    gateway/src/ipc_server.cpp
)
target_include_directories(gw_core PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/gateway/include"
)
target_link_libraries(gw_core PUBLIC emb_proto Threads::Threads ${SYS_NET_LIBS})

# ---- Standalone Gateway Executable ----
add_executable(th_gateway
    gateway/src/main.cpp
)
target_link_libraries(th_gateway PRIVATE gw_core)

# ---- C++ Unit Tests ----
enable_testing()
add_executable(gw_unit_tests
    gateway/tests/test_gateway.cpp
)
target_link_libraries(gw_unit_tests PRIVATE gw_core emb_agent)
add_test(NAME gw_unit_tests COMMAND gw_unit_tests)
