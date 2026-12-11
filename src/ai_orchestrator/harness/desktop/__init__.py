"""Build the native Mac client around Relay's existing authenticated workspace."""

from __future__ import annotations

import os
import platform
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

from ..service import ServiceError


BUNDLE_ID = "io.henriquegomes.relay"


def install_app(destination: Path, data_dir: Path, *, config_path: Path | None = None, version: str = "2.0.0") -> Path:
    if sys.platform != "darwin":
        raise ServiceError("The desktop app installer requires macOS.")
    destination = destination.expanduser().absolute()
    if destination.suffix != ".app" or destination.is_symlink():
        raise ServiceError("Choose a regular .app destination.")
    if destination.exists():
        try:
            previous = plistlib.loads((destination / "Contents/Info.plist").read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException) as error:
            raise ServiceError("The destination is not an existing Relay app; it was not replaced.") from error
        if previous.get("CFBundleIdentifier") != BUNDLE_ID:
            raise ServiceError("The destination belongs to another application.")
    source = Path(__file__).with_name("Relay.swift")
    if not source.is_file():
        raise ServiceError("The installed Relay package is missing its desktop source.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".relay-build-", dir=destination.parent) as temp:
        bundle = Path(temp) / "Relay.app"
        macos = bundle / "Contents/MacOS"
        resources = bundle / "Contents/Resources"
        macos.mkdir(parents=True)
        resources.mkdir()
        executable = macos / "Relay"
        info = {
            "CFBundleIdentifier": BUNDLE_ID, "CFBundleName": "Relay", "CFBundleDisplayName": "Relay",
            "CFBundleExecutable": "Relay", "CFBundlePackageType": "APPL", "CFBundleVersion": version,
            "CFBundleShortVersionString": version, "CFBundleIconFile": "Relay", "LSMinimumSystemVersion": "13.0",
            "NSHighResolutionCapable": True, "NSPrincipalClass": "NSApplication",
            "NSMicrophoneUsageDescription": "Relay uses the microphone only when you start voice input.",
            "NSSpeechRecognitionUsageDescription": "Relay transcribes your speech into an editable message using macOS speech recognition. If on-device recognition is unavailable, Apple's speech service may process the audio.",
            "NSCameraUsageDescription": "Relay uses the camera only when you choose to attach a camera image.",
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        }
        (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        launch = {"python": sys.executable, "dataDirectory": str(data_dir.expanduser().resolve())}
        if config_path:
            launch["configPath"] = str(config_path.expanduser().resolve())
        (resources / "RelayConfig.plist").write_bytes(plistlib.dumps(launch))
        try:
            target = platform.machine() + "-apple-macosx13.0"
            subprocess.run(["/usr/bin/xcrun", "swiftc", "-swift-version", "5", "-target", target, "-O", "-framework", "AppKit",
                            "-framework", "WebKit", "-framework", "UserNotifications", "-framework", "AVFoundation", "-framework", "Speech", str(source), "-o", str(executable)],
                           capture_output=True, text=True, check=True, timeout=180)
            iconset = Path(temp) / "Relay.iconset"
            iconset.mkdir()
            # Rasterise the same scalable artwork served by the web client.
            artwork = source.parent.parent / "web/icon.svg"
            for size in (16, 32, 128, 256, 512):
                for scale in (1, 2):
                    pixels = str(size * scale)
                    suffix = "@2x" if scale == 2 else ""
                    icon = iconset / f"icon_{size}x{size}{suffix}.png"
                    subprocess.run(["/usr/bin/sips", "-s", "format", "png", "-z", pixels, pixels,
                                    str(artwork), "--out", str(icon)],
                                   capture_output=True, check=True, timeout=20)
            subprocess.run(["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(resources / "Relay.icns")],
                           capture_output=True, check=True, timeout=20)
            subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(bundle)], capture_output=True, check=True, timeout=30)
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle)], capture_output=True, check=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as error:
            detail = getattr(error, "stderr", "") or ""
            if isinstance(detail, bytes):
                detail = detail.decode(errors="replace")
            raise ServiceError("Relay could not build the Mac app. " + detail[-2500:]) from error
        # Keep the existing app recoverable until the verified replacement lands.
        previous = Path(temp) / "Previous.app"
        if destination.exists():
            os.replace(destination, previous)
        try:
            os.replace(bundle, destination)
        except OSError:
            if previous.exists():
                os.replace(previous, destination)
            raise
    return destination
