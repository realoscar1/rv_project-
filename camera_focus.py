"""Optional Picamera2 autofocus controls, independently testable without Pi hardware."""
import logging


def configure_focus(camera, mode="continuous", speed="fast", lens=None, controls=None):
    """Return effective focus mode; do not send unsupported optional controls."""
    available = camera.camera_controls
    if "AfMode" not in available:
        if lens is not None:
            logging.warning("Manual focus unavailable on this camera")
        return "fixed"
    if controls is None:
        from libcamera import controls
    if lens is not None:
        if "LensPosition" not in available:
            logging.warning("LensPosition unavailable; using autofocus")
        else:
            camera.set_controls({"AfMode": controls.AfModeEnum.Manual, "LensPosition": lens})
            return "manual"
    camera.set_controls({"AfMode": controls.AfModeEnum.Continuous if mode == "continuous"
                         else controls.AfModeEnum.Auto})
    for key, enum_name, value in (("AfRange", "AfRangeEnum", "Full"),
                                  ("AfSpeed", "AfSpeedEnum", "Fast" if speed == "fast" else "Normal")):
        enum = getattr(controls, enum_name, None)
        if key in available and enum is not None and hasattr(enum, value):
            try:
                camera.set_controls({key: getattr(enum, value)})
            except (RuntimeError, ValueError, TypeError) as exc:
                logging.warning("Optional %s unavailable: %s", key, exc)
    return mode


def capture_focused(camera, mode):
    """Continuous mode avoids blocking autofocus cycles and extra metadata captures."""
    if mode == "each":
        try:
            if not camera.autofocus_cycle():
                logging.warning("Autofocus did not lock")
        except Exception as exc:
            logging.warning("Autofocus failed: %s", exc)
    request = camera.capture_request()
    try:
        return request.make_image("main").convert("RGB"), request.get_metadata()
    finally:
        request.release()
