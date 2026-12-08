#pragma once
// Product version: the only place the EXE's version lives in source. client.rc (version
// resource), app_ids.h (kProductVersion) and client_ui.cpp (title bar / about) all use it.
// Written by scripts/bump-version.ps1 -- build.ps1 raises DAF_VERSION_BUILD automatically when
// the EXE sources change; do not edit by hand. Plain #defines so the resource compiler reads it.
// source-sha256: 386fa9d4ae66254894abb84bde40547ed6bec87270f6b1eaae8b12612194b7d2
#define DAF_VERSION_MAJOR 0
#define DAF_VERSION_MINOR 3
#define DAF_VERSION_PATCH 0
#define DAF_VERSION_BUILD 8
#define DAF_VERSION_STRING "0.3.0.8"
#define DAF_VERSION_SHORT "0.3.0"
