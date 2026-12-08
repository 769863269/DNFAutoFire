#pragma once
// Product version: the only place the EXE's version lives in source. client.rc (version
// resource), app_ids.h (kProductVersion) and client_ui.cpp (title bar / about) all use it.
// Written by scripts/bump-version.ps1 -- build.ps1 raises DAF_VERSION_BUILD automatically when
// the EXE sources change; do not edit by hand. Plain #defines so the resource compiler reads it.
// source-sha256: 201a28a66a966f28abca68af9dcf1353976482b0ac1a136bc108586ac11d28d8
#define DAF_VERSION_MAJOR 0
#define DAF_VERSION_MINOR 3
#define DAF_VERSION_PATCH 0
#define DAF_VERSION_BUILD 20
#define DAF_VERSION_STRING "0.3.0.20"
#define DAF_VERSION_SHORT "0.3.0"
