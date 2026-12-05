from binascii import hexlify
from hashlib import sha256

import ujson as json
import utime as time
from esp32 import NVS
from rgb import FaceLEDNeoPixel
from settings import FACES, SOFTAP_CUTOUT, USB_CUTOUT, dprint
from util import str_to_epoch, suppress, time_iso


# NVS blob read buffer. Was 4000 and could fail-load near-full tracker JSON
# (especially if ephemeral upload keys bloated the blob), wiping open sessions.
NVS_BLOB_BUFFER_SIZE = 12288

# Keys that may be attached for a single upload payload but must not stay in NVS.
TRACKER_EPHEMERAL_KEYS = (
    "raw_config",
    "device",
    "calibration",
    "config_hash",
    "tracker_hash",
    "device_id",
)


def to_serializable(obj):
    """Recursively convert objects to JSON serializable format."""
    if isinstance(obj, Face):
        return obj.to_dict()
    elif isinstance(obj, list):
        return [to_serializable(item) for item in obj]
    elif isinstance(obj, dict):
        return {key: to_serializable(value) for key, value in obj.items()}
    return obj


def from_serializable(data):
    """Recursively convert dictionaries"""
    if isinstance(data, list):
        return [from_serializable(item) for item in data]
    elif isinstance(data, dict):
        return {key: from_serializable(value) for key, value in data.items()}
    return data


class FileSystem:
    default = None
    running = None
    startup = None
    _namespace = "storage"
    _key = "data"

    def __init__(self):
        self.nvs = NVS(self._namespace)
        self.running = self.deepcopy(self.default)
        self.running["last_changed"] = time_iso(time.localtime())
        self.load()  # try to restore saved state

    def save(self):
        try:
            blob = json.dumps(to_serializable(self.running))
            self.nvs.set_blob(self._key, blob)
            self.nvs.commit()  # atomic
        except Exception as e:
            dprint(f"WARN: NVS save failed: {e}")
            return None
        else:
            self.startup = self.deepcopy(self.running)
        return self.startup

    def load(self):
        buffer = bytearray(NVS_BLOB_BUFFER_SIZE)
        try:
            size = self.nvs.get_blob(self._key, buffer)
            if size > 0:
                blob = buffer[:size].decode("utf-8")
                loaded = json.loads(blob)
                self.startup = from_serializable(loaded)
                self.running = self.deepcopy(self.startup)
                dprint(f"INFO: Loaded {self._namespace} from NVS")
            else:
                self.startup = self.deepcopy(self.running)
        except OSError as e:
            dprint(f"WARN: NVS load failed ({e}), using defaults")
            self.startup = self.deepcopy(self.running)
        return self.startup

    def apply(self, config):
        self.running = self.deepcopy(config)
        self.running["last_changed"] = time_iso(time.localtime())
        return self.running

    def deepcopy(self, obj):
        if isinstance(obj, dict):
            return {k: self.deepcopy(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.deepcopy(i) for i in obj]
        return obj


EIGHT = (
    "top",
    "bottom",
    "left",
    "right",
    "front",
    "back",
    "front_cutout",
    "back_cutout",
)
SOFTAP_ORIENTATIONS = ("front_cutout", "back_cutout")


def _json_bool(value):
    return value is True or value is False


def map_is_authoritative(faces):
    """True only when both role keys are JSON booleans on each of the eight orientations, once."""
    if not isinstance(faces, list) or len(faces) != 8:
        return False
    seen = []
    for face in faces:
        if not isinstance(face, dict):
            return False
        orientation = face.get("orientation")
        if orientation not in EIGHT or orientation in seen:
            return False
        seen.append(orientation)
        if "softap_face" not in face or not _json_bool(face["softap_face"]):
            return False
        if "stop_face" not in face or not _json_bool(face["stop_face"]):
            return False
    return True


def settings_face_roles_on(remote_config):
    settings = remote_config.get("settings") if isinstance(remote_config, dict) else None
    if not isinstance(settings, dict):
        return False
    return settings.get("face_roles") is True


def normalize_face_roles(running):
    """Absent authority loads false. Do not treat a missing key as explicit false roles."""
    if not isinstance(running, dict):
        return
    roles = running.get("face_roles")
    if not isinstance(roles, dict) or "softap_authoritative" not in roles:
        running["face_roles"] = {"softap_authoritative": False}
        return
    if roles.get("softap_authoritative") is not True:
        roles["softap_authoritative"] = False


def softap_authoritative(tracker):
    try:
        roles = tracker.running.get("face_roles") or {}
    except Exception:
        return False
    return isinstance(roles, dict) and roles.get("softap_authoritative") is True


def face_is_stop(face, tracker=None):
    """USB cutout stays Stop until the map is authoritative."""
    if face is None:
        return False
    if softap_authoritative(tracker):
        return getattr(face, "stop_face", None) is True
    if getattr(face, "orientation", None) == USB_CUTOUT:
        return True
    return bool(getattr(face, "stop_face", False))


def face_is_softap(face, tracker=None):
    """Claimed portal role. Both cutouts true is not a portal. Missing authority keeps the compiled cutout."""
    if face is None:
        return False
    orientation = getattr(face, "orientation", None)
    if softap_authoritative(tracker):
        if orientation not in SOFTAP_ORIENTATIONS:
            return False
        if getattr(face, "softap_face", None) is not True:
            return False
        other = "front_cutout" if orientation == "back_cutout" else "back_cutout"
        other_face = getattr(tracker, other, None)
        if other_face is not None and getattr(other_face, "softap_face", None) is True:
            return False
        return True
    return orientation == SOFTAP_CUTOUT


def softap_paint_orientation(tracker):
    """Selected cutout, or the compiled back cutout when the map is not authoritative."""
    if not softap_authoritative(tracker):
        return SOFTAP_CUTOUT
    winners = []
    for name in SOFTAP_ORIENTATIONS:
        face = getattr(tracker, name, None)
        if face is not None and getattr(face, "softap_face", None) is True:
            winners.append(name)
    if len(winners) == 1:
        return winners[0]
    return None


def _paint_face_from_cloud(face_obj, face, authoritative):
    face_obj.activity_name = face["activity"]
    face_obj.activity_id = face["id"]
    if face.get("color"):
        face_obj.led_color = face["color"]
    face_obj.stop_face = face["stop_face"]
    if authoritative:
        face_obj.softap_face = face["softap_face"]
    else:
        face_obj.softap_face = None


def indicator_orientations(tracker):
    """Pickup blink: six flat faces plus cutouts that have an activity and are not SoftAP."""
    names = list(FACES) + [USB_CUTOUT, SOFTAP_CUTOUT]
    chosen = []
    for name in names:
        face = getattr(tracker, name, None)
        if face is None or not getattr(face, "activity_id", ""):
            continue
        if face_is_softap(face, tracker):
            continue
        chosen.append(name)
    return chosen


class Transition:
    def __init__(self, next_state, condition=None, action=None):
        self.next_state = next_state
        self.condition = condition or (lambda: True)
        self.action = action or (lambda: None)  # must be callable returning coroutine


class BaseFSM:
    def __init__(self):
        self.state = None
        self.rules = {}

    async def run_fsm(self):
        """
        Run the finite state machine until no more transitions are possible.
        """
        while True:
            transitions = self.rules.get(self.state, [])
            if not transitions:
                break
            dprint(f"[FSM:{self.__class__.__name__}] State: {self.state}")
            for transition in transitions:
                if not await self._evaluate(transition.condition):
                    continue
                result = self._execute(transition.action)
                with suppress(TypeError):
                    await result
                old_state = self.state
                self.state = transition.next_state
                dprint(f"   → {self.state}  (from {old_state})")
                break
            else:
                break

    async def _evaluate(self, thing):
        result = thing() if callable(thing) else thing

        try:
            await result
            return True
        except TypeError:
            return bool(result)

    def _execute(self, thing):
        result = thing() if callable(thing) else thing
        return result


class Config(FileSystem):
    _namespace = "config"
    _key = "cfg"
    default = {
        "last_changed": "",
        "hash_type": "sha256",
        "hash_digest": "",
        "calibration": {
            "mean": "",
            "stddev": "",
        },
        "settings": {
            "ota_enabled": True,
            "orientation_check_frequency": 10,
            "remote_server": "https://api.flipbuddy.app",
            "ap_mode_enabled": True,
            "pairing_identify": False,
            "active": True,
        },
        "device": {},
    }
    running = None
    startup = None
    _fs_name = "config"
    _fs_file = "startup_config"

    def __init__(self):
        super().__init__()
        # Integrity check: if the stored hash doesn't match what we compute from the
        # loaded data, treat the NVS entry as corrupt and reset to defaults.
        stored_hash = (self.startup or {}).get("hash_digest")
        self.apply(self.startup)
        if stored_hash and self.running.get("hash_digest") != stored_hash:
            dprint(
                "WARN: Config hash mismatch on load (possible NVS corruption) - resetting"
            )
            self.running = self.deepcopy(self.default)
            self.apply(self.running)
            self.save()

    def apply(self, config):
        self.running = self.deepcopy(config)
        self.running["hash_digest"] = self.hash_digest()
        self.running["last_changed"] = time_iso(time.localtime())
        return self.running

    def hash_digest(self):
        return hexlify(
            sha256(
                "||".join(
                    f"{key}@{value}" for key, value in self.running["settings"].items()
                ).encode("utf-8")
            ).digest()
        ).decode("utf-8")

    def apply_remote_config(self, config):
        try:
            running_device = self.running["device"]
            running_settings = self.running["settings"]
        except KeyError as e:
            self.running[e.args[0]] = {}

        try:
            if config.get("settings"):
                running_settings.update(
                    {
                        "orientation_check_frequency": config["settings"][
                            "orientation_check_frequency"
                        ],
                        "ota_enabled": config["settings"]["ota_enabled"],
                        "remote_server": config["settings"]["remote_server"],
                        "pairing_identify": bool(
                            config["settings"].get("pairing_identify", False)
                        ),
                        "active": bool(config["settings"].get("active", True)),
                        "ota_address": config["settings"].get("ota_address") or "",
                        "ota_version": config["settings"].get("ota_version") or "",
                        "ota_kind": config["settings"].get("ota_kind") or "",
                    }
                )
                from util import apply_stored_cap

                if apply_stored_cap is not None:
                    apply_stored_cap(running_settings, config["settings"])

            if config.get("device"):
                running_device.update(
                    {
                        "config": {
                            "name": config["device"]["config"]["name"],
                            "date_updated": config["device"]["config"]["date_updated"],
                            "hash_algorithm": config["device"]["config"][
                                "hash_algorithm"
                            ],
                        },
                        "device": {
                            "name": config["device"]["name"],
                            "id": config["device"]["id"],
                        },
                    }
                )
        except:
            dprint(f"----> {config}")
            raise


class Face:
    def __init__(
        self,
        orientation,
        activity_name,
        led_pin,
        led_color,
        led_class,
        np_obj,
        activity_id,
        stop_face,
        softap_face=None,
    ) -> None:
        self.orientation = orientation
        self.activity_name = activity_name
        self.activity_id = activity_id
        self.led_pin = led_pin
        self.led_color = led_color
        self.stop_face = stop_face
        self.softap_face = softap_face
        self.tracking = False
        self.started = ""
        self.finished = ""
        self.last_checked = ""
        # setattr(Face, orientation, self)
        self.led = led_class(
            self.led_pin,
            np_obj,
            mode="blinking",
            hex_code=self.led_color,
            duration_ms=1024 * 1.618,
            cycles=1,
        )

    def __str__(self):
        """Readable string representation of the Face object."""
        return (
            f"Face({self.orientation}, {self.activity_name}, LED: {self.led_color}, "
            f"Tracking: {self.tracking} Started: {self.started!r}, "
            f"Finished: {self.finished!r})"
        )

    def to_dict(self):
        """Convert Face instance to a dictionary."""
        payload = {
            "orientation": self.orientation,
            "activity_name": self.activity_name,
            "activity_id": self.activity_id,
            "led_pin": self.led_pin,
            "led_color": self.led_color,
            "stop_face": self.stop_face,
            "tracking": self.tracking,
            "started": self.started,
            "finished": self.finished,
            "last_checked": self.last_checked,
        }
        if self.softap_face is True or self.softap_face is False:
            payload["softap_face"] = self.softap_face
        return payload

    @classmethod
    def from_dict(cls, data, led_class, np_obj):
        """Create Face instance from a dictionary."""
        instance = cls(
            orientation=data["orientation"],
            activity_name=data["activity_name"],
            activity_id=data.get("activity_id"),
            led_pin=data["led_pin"],
            led_color=data["led_color"],
            stop_face=data.get("stop_face"),
            led_class=led_class,
            np_obj=np_obj,
        )
        instance.tracking = data.get("tracking", False)
        instance.started = data.get("started", "")
        instance.finished = data.get("finished", "")
        instance.last_checked = data.get("last_checked", "")
        raw_softap = data.get("softap_face", None)
        if "softap_face" in data and (raw_softap is True or raw_softap is False):
            instance.softap_face = raw_softap
        else:
            instance.softap_face = None
        return instance


class Tracker(FileSystem):
    _namespace = "tracker"
    _key = "trk"
    # 'color': '', 'orientation': 'bottom', 'activity': '', 'stop_face': False, 'id': '', 'tracking': ''
    default = {
        "last_changed": "",
        "profile": "default",
        "hash_type": "sha256",
        "hash_digest": "",
        "active_face": "",
        "face_roles": {"softap_authoritative": False},
        "last_config_uploaded": "",
        "last_config_upload_result": "",
        # Empty activity map by design — assign faces via free dashboard (or edit source).
        "faces": [
            {
                "orientation": "back",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "back",
                "led_color": "#EC1169",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "top",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "top",
                "led_color": "#EC1169",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "front",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "front",
                "led_color": "#EC1169",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "left",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "left",
                "led_color": "#EC1169",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "right",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "right",
                "led_color": "#EC1169",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "bottom",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "bottom",
                "led_color": "#EC1169",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "front_cutout",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "top",
                "led_color": "#11D6EC",
                "tracking": False,
                "stop_face": True,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "back_cutout",
                "activity_name": "",
                "activity_id": "",
                "led_pin": "bottom",
                "led_color": "#11D6EC",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
            {
                "orientation": "out_margin",
                "activity_name": "error",
                "activity_id": "",
                "led_pin": "top",
                "led_color": "#FF0000",
                "tracking": False,
                "stop_face": False,
                "started": "",
                "finished": "",
                "last_checked": "",
            },
        ],
        "tracking_log": {},
    }

    running = None
    startup = None
    _fs_name = "tracker"
    _fs_file = "saved_tracker"
    active_face = ""
    previous_face = ""

    def __init__(self, np_obj):
        self.np_obj = np_obj
        super().__init__()
        # Drop upload-only keys that may have been persisted by older firmware
        # (must strip startup before apply, or they reappear in running).
        if isinstance(self.startup, dict):
            for key in TRACKER_EPHEMERAL_KEYS:
                self.startup.pop(key, None)
        self.strip_ephemeral_keys()
        # Integrity check using the assignment hash (see hash_digest for excluded transients).
        stored_hash = (self.startup or {}).get("hash_digest")
        self.apply(self.startup)
        self.parse_faces()
        if stored_hash and self.running.get("hash_digest") != stored_hash:
            # Never wipe open sessions / tracking_log to factory defaults.
            # Recompute hash from loaded assignment fields and keep runtime state.
            dprint(
                "WARN: Tracker hash mismatch on load - repairing hash, "
                "preserving tracking_log and open sessions"
            )
            self.running["hash_digest"] = self.hash_digest()
            self.save()

    def strip_ephemeral_keys(self):
        """Remove keys that belong in the upload payload only, not NVS."""
        if not isinstance(self.running, dict):
            return
        for key in TRACKER_EPHEMERAL_KEYS:
            self.running.pop(key, None)

    def save(self):
        self.strip_ephemeral_keys()
        return FileSystem.save(self)

    def apply(self, config):
        self.running = self.deepcopy(config)
        self.strip_ephemeral_keys()
        self.running["faces"] = [
            f
            if isinstance(f, Face)
            else Face.from_dict(f, FaceLEDNeoPixel, self.np_obj)
            for f in self.running["faces"]
        ]
        self.running["hash_digest"] = self.hash_digest()
        self.running["last_changed"] = time_iso(time.localtime())
        self.active_face = self.running["active_face"]
        normalize_face_roles(self.running)
        self.parse_faces()
        return self.running

    def hash_digest(self):
        # Only hash "assignment" / profile data from the server.
        # Exclude transient runtime fields so the hash is stable for change detection.
        transient = {"last_checked", "tracking", "started", "finished"}
        return hexlify(
            sha256(
                "||".join(
                    f"{key}@{value}"
                    for face_config in self.running["faces"]
                    for key, value in face_config.to_dict().items()
                    if key not in transient
                ).encode("utf-8")
            ).digest()
        ).decode("utf-8")

    def parse_faces(self):
        for face in self.running["faces"]:
            setattr(self, face.orientation, face)

    def tracking_log_nonempty(self):
        log = self.running.get("tracking_log") or {}
        if not isinstance(log, dict):
            return bool(log)
        for entries in log.values():
            if entries:
                return True
        return False

    def _face_duration_seconds(self, face):
        """Return duration since face.started, or None if unusable."""
        if not getattr(face, "started", None):
            return None
        try:
            return time.time() - str_to_epoch(face.started)
        except (ValueError, TypeError, OverflowError, OSError):
            return None

    # This is to make sure we create ACL Anti Corruption Layer
    def apply_remote_config(self, config):
        faces = config.get("faces") if isinstance(config, dict) else None
        authoritative = settings_face_roles_on(config) and map_is_authoritative(faces)
        self.running["face_roles"] = {"softap_authoritative": authoritative}
        if not isinstance(faces, list):
            return
        if not authoritative:
            for orient_name in EIGHT:
                face_obj = getattr(self, orient_name, None)
                if face_obj is not None:
                    face_obj.softap_face = None
        for face in faces:
            if not isinstance(face, dict):
                continue
            orientation = face.get("orientation")
            face_obj = getattr(self, orientation, None) if orientation else None
            if face_obj is None:
                continue
            if authoritative or face.get("id") or face.get("stop_face"):
                _paint_face_from_cloud(face_obj, face, authoritative)

    async def stop_all(self):
        for face in self.running["faces"]:
            await self.stop_tracking(face)

    def set_active_face(self, face_name):
        self.active_face = self.running["active_face"] = face_name

    async def stop_tracking(self, face, force_log=False, min_duration_s=60):
        """
        End tracking on one face and optionally append tracking_log.

        force_log: used after power-loss / clock repair when we must not drop
        a session even if duration math is awkward (still requires activity_id).
        """
        if face.tracking:
            face.tracking = False
            face.finished = time_iso(time.localtime())
            duration = self._face_duration_seconds(face)
            should_log = False
            if face.activity_id:
                if force_log and face.started:
                    should_log = True
                elif duration is not None and duration >= min_duration_s:
                    should_log = True
            if should_log:
                self.tracking_log(face)
        dprint("stopping: " + str(face))
        await face.led.inactive()

    async def start_tracking(self, face):
        if face.orientation != self.active_face and self.active_face != "":
            dprint(
                f"\t--------- Flipped {self.active_face} -> {face.orientation} ----------"
            )
            previous_face = getattr(self, self.active_face)
            self.previous_face = previous_face.orientation
            await self.stop_tracking(previous_face)
        self.set_active_face(face.orientation)
        dprint("init: " + str(face))
        # face.led.active()
        face.last_checked = time_iso(time.localtime())
        if face.tracking:
            return
        face.tracking = True
        face.started = time_iso(time.localtime())

    def tracking_log(self, face: dict[str, str | bool]):
        log_entry = [
            face.orientation,
            face.activity_id,
            face.started,
            face.finished,
        ]
        if face.activity_id != "":
            try:
                face_log = self.running["tracking_log"][face.orientation]
            except KeyError:
                self.running["tracking_log"][face.orientation] = []
                face_log = self.running["tracking_log"][face.orientation]
            finally:
                face_log.append(",".join(log_entry))

    async def reconcile_open_sessions_after_time_sync(self):
        """
        After cold boot + NTP (or offline boot): never silently drop open sessions.

        - Valid started (<= now + 2 min skew): keep tracking so a later stop face logs.
        - Missing / unparseable / future started: force-close into tracking_log.
        """
        now = time.time()
        changed = False
        for face in self.running["faces"]:
            if not face.tracking:
                continue
            duration = self._face_duration_seconds(face)
            # Future start (clock was wrong when session opened) or unusable start.
            if duration is None or duration < -120:
                dprint(
                    "WARN: open session on",
                    face.orientation,
                    "has invalid started; force-closing into tracking_log",
                )
                if not face.started:
                    # Guarantee a start so the log line is well-formed.
                    face.started = time_iso(time.localtime(int(now - 60)))
                await self.stop_tracking(face, force_log=True, min_duration_s=0)
                changed = True
            else:
                # Resume open session across power-loss / deep sleep.
                dprint(
                    "INFO: resuming open session on",
                    face.orientation,
                    "started",
                    face.started,
                )
        if changed:
            self.save()
        return changed

    async def finalize_and_persist(self, active_orientation=None):
        """
        Finalize all open faces into tracking_log and save to NVS.

        Call before SoftAP soft_reset, and whenever leaving active tracking
        without going through a normal stop path.
        """
        await self.stop_all()
        if active_orientation:
            self.set_active_face(active_orientation)
        self.apply(self.running)
        self.save()

    def upload_config(self, config):
        self.running["tracking_log"] = {}
        self.running["last_config_uploaded"] = time_iso(time.localtime())
        self.running["last_config_upload_result"] = "success"
        self.save()
        time.sleep_ms(100)
