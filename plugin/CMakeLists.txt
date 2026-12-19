cmake_minimum_required(VERSION 3.25)

# The VST 3 SDK (MIT since 3.8). Default: third_party/vst3sdk, fetched by fllink/plugin_build.py.
set(vst3sdk_SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../third_party/vst3sdk" CACHE PATH "VST 3 SDK")
if(NOT EXISTS "${vst3sdk_SOURCE_DIR}/pluginterfaces")
    message(FATAL_ERROR "VST 3 SDK fehlt unter ${vst3sdk_SOURCE_DIR}")
endif()

project(FLLinkTap VERSION 0.1.0 DESCRIPTION "FLLink Tap: records a mixer track for FLLink")

set(SMTG_ENABLE_VST3_PLUGIN_EXAMPLES OFF CACHE BOOL "" FORCE)
set(SMTG_ENABLE_VST3_HOSTING_EXAMPLES OFF CACHE BOOL "" FORCE)
set(SMTG_ENABLE_VSTGUI_SUPPORT OFF CACHE BOOL "" FORCE)
set(SMTG_ENABLE_AUV2_BUILDS OFF CACHE BOOL "" FORCE)
set(SMTG_CREATE_PLUGIN_LINK OFF CACHE BOOL "" FORCE)      # `fllink install-plugin` copies the bundle
set(SMTG_RUN_VST_VALIDATOR OFF CACHE BOOL "" FORCE)
set(CMAKE_OSX_DEPLOYMENT_TARGET "11.0" CACHE STRING "" FORCE)

add_subdirectory(${vst3sdk_SOURCE_DIR} ${PROJECT_BINARY_DIR}/vst3sdk)
smtg_enable_vst3_sdk()

smtg_add_vst3plugin(FLLinkTap
    source/fllinktap.cpp
    ${vst3sdk_SOURCE_DIR}/public.sdk/source/vst/vstsinglecomponenteffect.cpp
)
target_compile_features(FLLinkTap PRIVATE cxx_std_17)
target_link_libraries(FLLinkTap PRIVATE sdk)
smtg_target_set_bundle(FLLinkTap BUNDLE_IDENTIFIER org.fllink.tap COMPANY_NAME "FLLink")
