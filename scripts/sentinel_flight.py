"""Keyboard menu for the enrolled, local ArduCopter SITL console."""

import math
import sys
from collections.abc import Callable
from threading import Condition, Event
from time import monotonic
from typing import TYPE_CHECKING, Any

from pymavlink import mavutil

if TYPE_CHECKING:
    from curses import window

MENU_STOP = Event()
MENU_CLOSED = Event()
ITEMS = ("Arm", "Takeoff", "Change altitude", "Move", "Hover", "Land",
         "Return to launch", "Disarm", "Exit")
TRACKED = {"HEARTBEAT", "GLOBAL_POSITION_INT", "EKF_STATUS_REPORT",
           "EXTENDED_SYS_STATE", "GPS_RAW_INT", "STATUSTEXT"}
FRESH_SECONDS = 4.0


def bounded_number(value: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    if not low <= number <= high:
        raise ValueError(f"Enter a number from {low:g} to {high:g}.")
    return number


def destination(lat: float, lon: float, direction: str, distance: float) -> tuple[float, float]:
    bearings = {"N": 0, "E": 90, "S": 180, "W": 270}
    if direction not in bearings:
        raise ValueError("Enter a direction of N, E, S or W.")
    bearing = math.radians(bearings[direction])
    latitude, longitude = math.radians(lat), math.radians(lon)
    arc = distance / 6_371_008.8
    target = math.asin(
        math.sin(latitude) * math.cos(arc) + math.cos(latitude) * math.sin(arc) * math.cos(bearing)
    )
    meridian = longitude + math.atan2(
        math.sin(bearing) * math.sin(arc) * math.cos(latitude),
        math.cos(arc) - math.sin(latitude) * math.sin(target),
    )
    return math.degrees(target), (math.degrees(meridian) + 180) % 360 - 180


class FlightSession:
    def __init__(self, send: Callable[[str], None], system: int, component: int) -> None:
        self.send = send
        self.system = system
        self.component = component
        self.changed = Condition()
        self.messages: dict[str, tuple[float, Any]] = {}
        self.acknowledgements: dict[int, tuple[float, Any]] = {}

    def receive(self, message: Any) -> None:
        if (
            not message.get_signed()
            or message.get_srcSystem() != self.system
            or message.get_srcComponent() != self.component
        ):
            return
        name = message.get_type()
        with self.changed:
            if name == "COMMAND_ACK":
                self.acknowledgements[message.command] = (monotonic(), message)
            elif name in TRACKED:
                self.messages[name] = (monotonic(), message)
            else:
                return
            self.changed.notify_all()

    def latest(self, kind: str, after: float = 0.0) -> Any:
        with self.changed:
            at, message = self.messages.get(kind, (0, None))
            if at >= after and monotonic() - at < FRESH_SECONDS:
                return message
        return None

    def wait_for(self, predicate: Callable[[], Any], seconds: float = 8) -> Any:
        deadline = monotonic() + seconds
        with self.changed:
            while not MENU_STOP.is_set() and monotonic() < deadline:
                result = predicate()
                if result is not None:
                    return result
                self.changed.wait(0.2)
        return None

    def details(self, sent_at: float) -> str:
        status = self.latest("STATUSTEXT", sent_at)
        if status is None or status.severity > mavutil.mavlink.MAV_SEVERITY_WARNING:
            return ""
        return " " + "".join(char for char in str(status.text) if char.isprintable())

    def request(
        self, command: str, announce: Callable[[str], None], acknowledgement: int,
    ) -> str:
        def reply() -> Any:
            at, message = self.acknowledgements.get(acknowledgement, (0, None))
            if at >= sent_at and message.result != mavutil.mavlink.MAV_RESULT_IN_PROGRESS:
                return message
            return None

        announce(command)
        with self.changed:
            sent_at = monotonic()
            self.send(command)
        result = self.wait_for(reply)
        if result is None:
            raise RuntimeError("No signed command acknowledgement received." + self.details(sent_at))
        code = mavutil.mavlink.enums["MAV_RESULT"].get(result.result)
        response = code.name if code else f"MAVLink result {result.result}"
        return response + self.details(sent_at)

    def mode(self, target: str, announce: Callable[[str], None]) -> str:
        heartbeat = self.latest("HEARTBEAT")
        if heartbeat is not None and mavutil.mode_string_v10(heartbeat) == target:
            return f"Signed heartbeat confirms {target}."
        command = f"mode {target}"
        announce(command)
        with self.changed:
            sent_at = monotonic()
            self.send(command)

        def confirmed() -> Any:
            message = self.latest("HEARTBEAT", sent_at)
            return message if message is not None and mavutil.mode_string_v10(message) == target else None

        if self.wait_for(confirmed) is None:
            raise RuntimeError(f"No signed heartbeat confirmed {target}." + self.details(sent_at))
        return f"Signed heartbeat confirms {target}."

    def position(self) -> tuple[float, float, float]:
        position = self.latest("GLOBAL_POSITION_INT")
        gps = self.latest("GPS_RAW_INT")
        ekf = self.latest("EKF_STATUS_REPORT")
        required = mavutil.mavlink.EKF_POS_HORIZ_ABS | mavutil.mavlink.EKF_POS_VERT_ABS
        if position is None or gps is None or gps.fix_type < 3 or ekf is None or (
            (ekf.flags & required) != required
            or ekf.flags & (mavutil.mavlink.EKF_CONST_POS_MODE | mavutil.mavlink.EKF_UNINITIALIZED)
        ):
            raise RuntimeError("Wait for the simulator's GPS and EKF to initialize.")
        return position.lat / 1e7, position.lon / 1e7, position.relative_alt / 1000

    def operation(self, item: str, inputs: list[str], announce: Callable[[str], None]) -> str:
        mav = mavutil.mavlink
        heartbeat = self.latest("HEARTBEAT")
        if heartbeat is None:
            raise RuntimeError("No recent signed simulator heartbeat. Retry when SITL is ready.")
        armed = bool(heartbeat.base_mode & mav.MAV_MODE_FLAG_SAFETY_ARMED)
        landed = self.latest("EXTENDED_SYS_STATE")
        on_ground = landed is not None and landed.landed_state == mav.MAV_LANDED_STATE_ON_GROUND
        airborne = landed is not None and landed.landed_state == mav.MAV_LANDED_STATE_IN_AIR

        if item in ("Arm", "Disarm"):
            if armed == (item == "Arm"):
                state = "armed" if armed else "disarmed"
                return f"Signed heartbeat reports the simulator is already {state}."
            if not on_ground:
                if item == "Disarm":
                    raise RuntimeError("Wait for signed ground confirmation. Land before disarming.")
                raise RuntimeError("Wait for signed confirmation that the simulator is on the ground.")
            if item == "Arm":
                self.position()
                self.mode("GUIDED", announce)
            command = "arm throttle" if item == "Arm" else "disarm"
            sent_at = monotonic()
            result = self.request(command, announce, mav.MAV_CMD_COMPONENT_ARM_DISARM)
            if not result.startswith("MAV_RESULT_ACCEPTED"):
                return result

            def confirmed_arming() -> Any:
                message = self.latest("HEARTBEAT", sent_at)
                if message is not None and bool(
                    message.base_mode & mav.MAV_MODE_FLAG_SAFETY_ARMED
                ) == (item == "Arm"):
                    return message
                return None

            if self.wait_for(confirmed_arming) is None:
                return result + ". No signed heartbeat confirmed the requested arming state."
            return result + (". Armed state confirmed." if item == "Arm" else ". Disarmed state confirmed.")

        if not armed:
            raise RuntimeError("Arm the simulator first.")
        if item == "Land":
            return self.mode("LAND", announce)
        if item == "Takeoff":
            if not on_ground:
                raise RuntimeError("Takeoff requires signed confirmation that the simulator is on the ground.")
            altitude = bounded_number(inputs[0], 2, 120)
            self.position()
            self.mode("GUIDED", announce)
            return self.request(f"takeoff {altitude:g}", announce, mav.MAV_CMD_NAV_TAKEOFF)

        if not airborne:
            raise RuntimeError("Wait for signed confirmation that the simulator is airborne.")
        lat, lon, altitude = self.position()
        if item == "Hover":
            return self.mode("LOITER", announce)
        if item == "Return to launch":
            return self.mode("RTL", announce)
        if item == "Change altitude":
            altitude = bounded_number(inputs[0], 2, 120)
        elif item == "Move":
            lat, lon = destination(lat, lon, inputs[0].strip().upper(), bounded_number(inputs[1], 1, 100))
        else:
            raise ValueError("Unknown flight operation.")
        return self.request(
            f"guided {lat:.7f} {lon:.7f} {altitude:.2f}", announce, mav.MAV_CMD_DO_REPOSITION,
        )


def draw(screen: "window", lines: list[str], selected: int = -1) -> None:
    import curses

    screen.erase()
    rows, columns = screen.getmaxyx()
    for row, line in enumerate(["SENTINEL UAV — FLIGHT OPERATIONS", "", *lines][: rows - 1]):
        screen.addnstr(row, 0, line, max(0, columns - 1), curses.A_REVERSE if row == selected + 2 and selected >= 0 else 0)
    screen.refresh()


def prompt(screen: "window", label: str) -> str | None:
    import curses

    value = ""
    while not MENU_STOP.is_set():
        draw(screen, [label + value, "", "Enter Confirm | Esc Back"])
        key = screen.getch()
        if key == 27:
            return None
        if key in (10, 13, curses.KEY_ENTER):
            return value
        if key in (8, 127, curses.KEY_BACKSPACE):
            value = value[:-1]
        elif 32 <= key <= 126 and len(value) < 16:
            value += chr(key)
    return None


def menu(screen: "window", session: FlightSession) -> None:
    import curses

    screen.timeout(150)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    selection = 0
    enter = (10, 13, curses.KEY_ENTER)
    prompts = {
        "Takeoff": ("Enter altitude (m): ",),
        "Change altitude": ("Enter altitude (m): ",),
        "Move": ("Direction (N/E/S/W): ", "Distance (m): "),
    }
    while not MENU_STOP.is_set():
        lines = [("> " if i == selection else "  ") + item for i, item in enumerate(ITEMS)]
        draw(screen, [*lines, "", "↑ ↓ Navigate | Enter Select | Esc Back"], selection)
        key = screen.getch()
        if key in (curses.KEY_UP, curses.KEY_DOWN):
            selection = (selection + (-1 if key == curses.KEY_UP else 1)) % len(ITEMS)
        if key not in enter:
            continue
        item = ITEMS[selection]
        if item == "Exit":
            break
        inputs = []
        for label in prompts.get(item, ()):
            value = prompt(screen, label)
            if value is None:
                break
            inputs.append(value)
        else:
            messages: list[str] = []

            def announce(command: str) -> None:
                messages.append(f"Executing: {command}")
                draw(screen, messages)

            try:
                result = session.operation(item, inputs, announce)
            except (ValueError, RuntimeError) as error:
                result = str(error)
            draw(screen, [*messages, "", result, "", "Enter or Esc Back"])
            while not MENU_STOP.is_set() and screen.getch() not in (*enter, 27):
                pass


def run_menu(session: FlightSession, proxy_stop: Event) -> None:
    import curses

    try:
        curses.wrapper(menu, session)
        MENU_CLOSED.set()
    except curses.error:
        if sys.__stderr__ is not None:
            print("Could not display the flight menu. Use an Ubuntu terminal or the raw MAVProxy console.",
                  file=sys.__stderr__, flush=True)
        raise
    finally:
        proxy_stop.set()
