cmake_minimum_required(VERSION 3.25)

# The VST 3 SDK (MIT since 3.8). Default: third_party/vst3sdk, fetched by fllink/plugin_build.py.
set(vst3sdk_SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../third_party/vst3sdk" CACHE PATH "VST 3 SDK")
if(NOT EXISTS "${vst3sdk_SOURCE_DIR}/pluginterfaces")
    message(FATAL_ERROR "VST 3 SDK missing at ${vst3sdk_SOURCE_DIR}")
endif()

# One version for FLLink and the plug-in: read it from fllink/__init__.py.
# A configure dependency, so an incremental build picks up a new version (it showed the old one before).
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/../fllink/__init__.py")
file(STRINGS "${CMAKE_CURRENT_SOURCE_DIR}/../fllink/__init__.py" fllink_version_line REGEX "^__version__ = ")
string(REGEX MATCH "[0-9]+\\.[0-9]+\\.[0-9]+" FLLINK_VERSION "${fllink_version_line}")
if(NOT FLLINK_VERSION)
    message(FATAL_ERROR "No __version__ found in fllink/__init__.py")
endif()

project(FLLinkTap VERSION ${FLLINK_VERSION} DESCRIPTION "FLLink Tap: records a mixer track for FLLink")
if(APPLE)
    enable_language(OBJC OBJCXX)      # VSTGUI's Cocoa code; must be enabled here, not in the SDK's subfolder
endif()

set(SMTG_ENABLE_VST3_PLUGIN_EXAMPLES OFF CACHE BOOL "" FORCE)
set(SMTG_ENABLE_VST3_HOSTING_EXAMPLES OFF CACHE BOOL "" FORCE)
set(SMTG_ENABLE_VSTGUI_SUPPORT ON CACHE BOOL "" FORCE)          # the small status window
set(VSTGUI_STANDALONE OFF CACHE BOOL "" FORCE)
set(VSTGUI_TOOLS OFF CACHE BOOL "" FORCE)
set(VSTGUI_UISCRIPTING OFF CACHE BOOL "" FORCE)
set(SMTG_ENABLE_AUV2_BUILDS OFF CACHE BOOL "" FORCE)
set(SMTG_CREATE_PLUGIN_LINK OFF CACHE BOOL "" FORCE)      # `fllink install-plugin` copies the bundle
set(SMTG_RUN_VST_VALIDATOR OFF CACHE BOOL "" FORCE)
set(CMAKE_OSX_DEPLOYMENT_TARGET "11.0" CACHE STRING "" FORCE)

add_subdirectory(${vst3sdk_SOURCE_DIR} ${PROJECT_BINARY_DIR}/vst3sdk)
smtg_enable_vst3_sdk()

smtg_add_vst3plugin(FLLinkTap
    source/fllinktap.cpp
    source/tapeditor.cpp
    ${vst3sdk_SOURCE_DIR}/public.sdk/source/vst/vstsinglecomponenteffect.cpp
)
target_compile_features(FLLinkTap PRIVATE cxx_std_17)
# The commit it was built from, shown in the window: a live test can see which build FL has loaded (TR, 20 Dec 2026)
set(FLLINK_BUILD "dev")
find_package(Git QUIET)
if(GIT_FOUND)
    execute_process(COMMAND ${GIT_EXECUTABLE} rev-parse --short=7 HEAD WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
                    OUTPUT_VARIABLE FLLINK_BUILD OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
    if(NOT FLLINK_BUILD)
        set(FLLINK_BUILD "dev")
    endif()
endif()
target_compile_definitions(FLLinkTap PRIVATE FLLINK_VERSION_STR="${PROJECT_VERSION}" FLLINK_BUILD_STR="${FLLINK_BUILD}")
target_link_libraries(FLLinkTap PRIVATE sdk vstgui_support)
smtg_target_set_bundle(FLLinkTap BUNDLE_IDENTIFIER org.fllink.tap COMPANY_NAME "FLLink")

# A small host that lets the built plug-in record one take without FL (tests/test_tap_plugin.py). Not built by default:
#   cmake --build build/plugin --config Release --target FLLinkTapHost
set(host_module linux.cpp)
if(APPLE)
    set(host_module mac.mm)
elseif(WIN32)
    set(host_module win32.cpp)
endif()
set(host_module "${vst3sdk_SOURCE_DIR}/public.sdk/source/vst/hosting/module_${host_module}")
if(APPLE)
    set_source_files_properties("${host_module}" PROPERTIES COMPILE_FLAGS "-fobjc-arc")
endif()
add_executable(FLLinkTapHost EXCLUDE_FROM_ALL tests/take_host.cpp "${host_module}")
target_compile_features(FLLinkTapHost PRIVATE cxx_std_17)
target_include_directories(FLLinkTapHost PRIVATE "${vst3sdk_SOURCE_DIR}")
target_link_libraries(FLLinkTapHost PRIVATE sdk_hosting)
if(APPLE)
    target_link_libraries(FLLinkTapHost PRIVATE "-framework Cocoa")
elseif(UNIX)
    target_link_libraries(FLLinkTapHost PRIVATE ${CMAKE_DL_LIBS} pthread)
endif()
set_target_properties(FLLinkTapHost PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/host/$<0:>")
