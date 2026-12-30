#pragma once
#include <windows.h>
#include <functional>
#include <memory>
#include <string>
#include <vector>
#include "client_config.h"

namespace dafclient {

// A duplicate launch posts this registered message to the running client's main
// window, which then shows itself with a friendly notice instead of failing silently.
constexpr wchar_t kMainWindowClass[] = L"DAF.Native.Client";
constexpr wchar_t kShowRunningMessage[] = L"DNFAutoFire.Client.ShowRunning.{B797BFB2-305A-44DC-9E06-76D6CC424419}";

// Keep in-window popovers (profile "more" menu, "+N" overflow list) inside the
// content area so a menu on the leftmost or rightmost tab never leaves the window.
constexpr float clampPopupLeft(float preferredLeft, float width, float margin = 40.f, float windowWidth = 1280.f) {
    const float hi = windowWidth - margin - width;
    return preferredLeft < margin ? margin : (preferredLeft > hi ? hi : preferredLeft);
}

struct UiCallbacks {
    std::function<bool(const Profile&, const Settings&)> start;
    std::function<bool()> stop;
    // Called after every committed (automatically saved) change; the runtime
    // re-applies it, keeping the current running state.
    std::function<void(const Profile&, const Settings&)> settingsChanged;
    // Reconfigure without changing the running state. Used by the engine-restart
    // action when the engine is stopped, so no hook is briefly installed.
    std::function<bool(const Profile&, const Settings&, bool)> reconfigure;
    std::function<void()> quit;
    std::function<void(const std::wstring&)> reportError;
};

// The UI only edits configuration. All physical input and synthetic output
// belongs to the controller, including global hotkeys.
class ClientUi {
public:
    ClientUi(HINSTANCE instance, Store& store, UiCallbacks callbacks);
    ~ClientUi();
    ClientUi(const ClientUi&) = delete;
    ClientUi& operator=(const ClientUi&) = delete;
    // visible: real client with tray icon; showWindow=false keeps the main
    // window hidden (tray only) so an auto-started client never flashes.
    bool create(bool visible = true, bool showWindow = true);
    HWND window() const;
    const Profile& currentProfile() const;
    const Settings& settings() const;
    void show();
    void quickSwitch();
    bool start(bool saveFirst = true);
    bool stop();
    // Rebuild the engine/hook from the current config. When not running, only
    // reconfigure the stopped engine without briefly installing the hook.
    bool restartEngine();
    void toggle();
    // Hotkey (game = the foreground DNF window) or tray menu: toggle, then show the
    // in-game notice in the bottom-right corner of the game (never takes focus).
    void togglePower(HWND game = nullptr);
    void toggleRun(HWND game = nullptr);
    HWND noticeWindow() const;       // Tests: the notice window,
    std::wstring noticeText() const; // and what it last said ("title · detail").
    void setRunning(bool running);
    void setStatus(const std::wstring& text);     // Error line in the footer.
    void showHint(const std::wstring& text);      // Friendly (non-error) footer line.
    // Measured engine stats (from AF_Stats): cumulative injected edges, skipped
    // periods, whether the high-resolution timer is active, and engine running.
    // Used to show a live "measured" readout beside the theoretical rate.
    void setStats(unsigned long long edges, unsigned long long skipped, bool highRes, bool running);
    void quit();                                  // Stop, release keys and leave the message loop.
    bool processMessage(MSG& message);

    // Semantic operations behind the mouse UI; also used by automated tests.
    bool keyEnabled(const std::wstring& key) const;
    void setKeyEnabled(const std::wstring& key, bool enabled);
    void setTiming(std::uint64_t downUs, std::uint64_t upUs);
    void setRunScope(bool perProfile);
    std::vector<std::wstring> runKeys() const;
    bool selectProfile(const std::wstring& name);
    bool cloneProfile();
    bool renameProfile(const std::wstring& name);
    bool flush();                 // Commits a pending automatic save immediately.
    std::wstring status() const;  // Last status or error line shown in the footer.
    bool running() const;
    // Service drawer (lists: 0 kill, 1 limit, 2 autoStart, 3 autoStop).
    const ServiceOptions& serviceOptions() const;
    bool addServiceItem(int list, const std::wstring& value);
    bool removeServiceItem(int list, size_t index);   // False for the client's own autoStart entry.
    bool flushService();
    void openServicePage();
    std::wstring serviceNotice() const;           // Non-empty while an old stand-alone service still runs.
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
}
