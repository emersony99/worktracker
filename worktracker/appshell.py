"""Native macOS window for the local hourly dashboard.

PyObjC imports stay inside ``main`` so importing this module remains safe when
the optional macOS dependencies are not installed.
"""
from __future__ import annotations

import socket
import threading
import time

from . import config as _config

_HOST = "127.0.0.1"
_STARTUP_TIMEOUT_SECONDS = 10.0
_WINDOW_WIDTH = 1200.0
_WINDOW_HEIGHT = 800.0
_WINDOW_MIN_WIDTH = 900.0
_WINDOW_MIN_HEIGHT = 640.0
_DRAG_REGION_HEIGHT = 28.0


def _start_dashboard(port: int) -> threading.Thread:
    from .dashboard import server

    thread = threading.Thread(
        target=server.run,
        kwargs={"port": port},
        name="hourly-dashboard",
        daemon=True,
    )
    thread.start()
    return thread


def _wait_for_dashboard(port: int) -> None:
    deadline = time.monotonic() + _STARTUP_TIMEOUT_SECONDS
    while True:
        try:
            with socket.create_connection((_HOST, port), timeout=0.1):
                return
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"hourly dashboard did not start on {_HOST}:{port}"
                ) from None
            time.sleep(0.05)


def _select_dashboard_port(configured_port: int) -> int:
    """Return the configured port, or an OS-assigned free one if it is taken."""
    # ponytail: probe-bind then close, so another process can steal the port
    # before Flask binds it. Losing that race costs a failed launch, not data.
    # Fix by passing a pre-bound socket to Flask if it ever actually bites.
    for port in (configured_port, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((_HOST, port))
            except OSError:
                continue
            return int(probe.getsockname()[1])
    raise RuntimeError("no free port for the hourly dashboard")


def _run_native_window(url: str) -> int:
    try:
        from Cocoa import (
            NSApplication,
            NSApplicationActivationPolicyRegular,
            NSBackingStoreBuffered,
            NSMakeRect,
            NSMakeSize,
            NSMenu,
            NSMenuItem,
            NSObject,
            NSURL,
            NSURLRequest,
            NSView,
            NSViewHeightSizable,
            NSViewMinYMargin,
            NSViewWidthSizable,
            NSWindow,
            NSWindowStyleMaskClosable,
            NSWindowStyleMaskFullSizeContentView,
            NSWindowStyleMaskMiniaturizable,
            NSWindowStyleMaskResizable,
            NSWindowStyleMaskTitled,
            NSWindowTitleHidden,
            NSWorkspace,
        )
        from WebKit import (
            WKNavigationActionPolicyAllow,
            WKNavigationActionPolicyCancel,
            WKWebView,
            WKWebViewConfiguration,
        )
    except ImportError as exc:
        raise SystemExit(
            "hourly's native app requires the macOS dependencies; "
            "install them with: python3 -m pip install -e '.[mac]'"
        ) from exc

    # WKWebView consumes mouse-downs instead of yielding them to the window.
    # Keep a transparent native strip above it as an explicit drag affordance.
    class DragRegion(NSView):
        def mouseDown_(self, event) -> None:
            window = self.window()
            if window is not None:
                window.performWindowDragWithEvent_(event)

    class HourlyAppDelegate(NSObject):
        def applicationDidFinishLaunching_(self, notification) -> None:
            del notification
            frame = NSMakeRect(0.0, 0.0, _WINDOW_WIDTH, _WINDOW_HEIGHT)
            style = (
                NSWindowStyleMaskTitled
                | NSWindowStyleMaskClosable
                | NSWindowStyleMaskMiniaturizable
                | NSWindowStyleMaskResizable
                | NSWindowStyleMaskFullSizeContentView
            )
            self.window = (
                NSWindow.alloc()
                .initWithContentRect_styleMask_backing_defer_(
                    frame,
                    style,
                    NSBackingStoreBuffered,
                    False,
                )
            )
            self.window.setTitlebarAppearsTransparent_(True)
            self.window.setTitleVisibility_(NSWindowTitleHidden)
            self.window.setMovableByWindowBackground_(True)
            self.window.setContentMinSize_(
                NSMakeSize(_WINDOW_MIN_WIDTH, _WINDOW_MIN_HEIGHT)
            )
            self.window.center()
            self.window.setFrameAutosaveName_("hourly-main-window")

            configuration = WKWebViewConfiguration.alloc().init()
            self.webview = (
                WKWebView.alloc().initWithFrame_configuration_(
                    frame,
                    configuration,
                )
            )
            self.webview.setAutoresizingMask_(
                NSViewWidthSizable | NSViewHeightSizable
            )
            self.webview.setValue_forKey_(False, "drawsBackground")
            self.webview.setNavigationDelegate_(self)

            self.content_view = NSView.alloc().initWithFrame_(frame)
            self.content_view.addSubview_(self.webview)
            drag_frame = NSMakeRect(
                0.0,
                _WINDOW_HEIGHT - _DRAG_REGION_HEIGHT,
                _WINDOW_WIDTH,
                _DRAG_REGION_HEIGHT,
            )
            self.drag_region = DragRegion.alloc().initWithFrame_(drag_frame)
            self.drag_region.setAutoresizingMask_(
                NSViewWidthSizable | NSViewMinYMargin
            )
            self.content_view.addSubview_(self.drag_region)
            self.window.setContentView_(self.content_view)

            dashboard_url = NSURL.URLWithString_(self.dashboard_url)
            self.webview.loadRequest_(
                NSURLRequest.requestWithURL_(dashboard_url)
            )
            self.window.makeKeyAndOrderFront_(None)
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

        def webView_decidePolicyForNavigationAction_decisionHandler_(
            self,
            webview,
            navigation_action,
            decision_handler,
        ) -> None:
            del webview
            url = navigation_action.request().URL()
            scheme = str(url.scheme() or "").lower()
            host = str(url.host() or "").lower()
            if scheme in {"http", "https"} and host != _HOST:
                NSWorkspace.sharedWorkspace().openURL_(url)
                decision_handler(WKNavigationActionPolicyCancel)
                return
            decision_handler(WKNavigationActionPolicyAllow)

        def reloadPage_(self, sender) -> None:
            del sender
            if getattr(self, "webview", None) is not None:
                self.webview.reload()

        def applicationShouldTerminateAfterLastWindowClosed_(
            self, application
        ) -> bool:
            del application
            return True

    def add_submenu(main_menu, title: str):
        menu_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            title,
            None,
            "",
        )
        submenu = NSMenu.alloc().initWithTitle_(title)
        menu_item.setSubmenu_(submenu)
        main_menu.addItem_(menu_item)
        return submenu

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
    delegate = HourlyAppDelegate.alloc().init()
    delegate.dashboard_url = url
    app.setDelegate_(delegate)

    main_menu = NSMenu.alloc().initWithTitle_("Main Menu")
    app_menu = add_submenu(main_menu, "hourly")
    quit_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Quit hourly",
        "terminate:",
        "q",
    )
    quit_item.setTarget_(app)
    app_menu.addItem_(quit_item)

    file_menu = add_submenu(main_menu, "File")
    # Target nil: AppKit walks the responder chain to the key window, which
    # already implements performClose:. No delegate method needed.
    close_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Close Window",
        "performClose:",
        "w",
    )
    file_menu.addItem_(close_item)

    view_menu = add_submenu(main_menu, "View")
    reload_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Reload",
        "reloadPage:",
        "r",
    )
    reload_item.setTarget_(delegate)
    view_menu.addItem_(reload_item)
    app.setMainMenu_(main_menu)

    app.run()
    return 0


def main() -> int:
    """Start the dashboard and display it in a native macOS window."""
    port = _select_dashboard_port(_config.load_config().dashboard_port)
    _start_dashboard(port)
    _wait_for_dashboard(port)
    return _run_native_window(f"http://{_HOST}:{port}")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
