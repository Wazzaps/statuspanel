"""The weather of macOS at the current location, or a default one if it can't be found. There is none on other systems.

Only apps that are signed for it can ask macOS for the weather, but the Shortcuts app can do it for us. That takes a
shortcut that has to be added once, see `set_up`.
"""

import asyncio
import logging
import plistlib
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from desk_data import MockData, Weather
from desk_power import wait_awake

log = logging.getLogger("desk.weather")

SHORTCUT = "Status Panel Weather"
# When the current one can't be found. It's a part of the shortcut, so after a change add that again
DEFAULT_LOCATION = "Tel Aviv"
DEFAULT_COORDINATES = {"latitude": 32.0853, "longitude": 34.7818}

REFRESH_INTERVAL = 10 * 60
# Whenever the shortcut fails macOS shows a notification, so don't try too often, and not right after waking up when
# there is no network and location yet. The notification even turns on the screen for half a minute, that's not enough
RETRY_INTERVAL = 60  # Twice as long after every failure
MAX_RETRY_INTERVAL = 60 * 60
SETTLE_TIME = 60
RUN_TIMEOUT = 60  # The first time it asks for permission to use the location

RAIN_NOTICE = timedelta(hours=12)
# By what macOS calls the conditions in English. In other languages it's always a cloud, with the right text
SNOW = re.compile(r"snow|sleet|flurries|blizzard|wintry|freezing", re.IGNORECASE)
RAIN = re.compile(r"rain|drizzle|shower|storm|hail|hurricane", re.IGNORECASE)
CLEAR = re.compile(r"clear|sunny|hot", re.IGNORECASE)


class WeatherError(Exception):
    pass


async def keep_weather_updated(data: MockData) -> None:
    """Replaces the made up weather, with None when there is no way to get it."""
    data.weather = None
    if sys.platform != "darwin":
        return
    last_error = ""
    retry_interval = RETRY_INTERVAL
    await wait_awake(0, SETTLE_TIME)
    while True:
        try:
            data.weather = await fetch_weather()
            last_error = ""
            retry_interval = RETRY_INTERVAL
        except (WeatherError, OSError) as e:
            data.weather = None
            if str(e) != last_error:
                last_error = str(e)
                log.warning("no weather, so it's hidden: %s", e)
        if data.weather is not None:
            await wait_awake(REFRESH_INTERVAL, SETTLE_TIME)
        else:
            await wait_awake(retry_interval, SETTLE_TIME)
            retry_interval = min(retry_interval * 2, MAX_RETRY_INTERVAL)


async def run_command(*command: str) -> str:
    process = await asyncio.create_subprocess_exec(
        *command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        output, error = await asyncio.wait_for(process.communicate(), RUN_TIMEOUT)
    except TimeoutError:
        raise WeatherError(f"{command[0]} didn't finish in time") from None
    finally:
        if process.returncode is None:
            process.kill()
    if process.returncode != 0:
        raise WeatherError(error.decode(errors="replace").strip() or f"{command[0]} failed")
    return output.decode()


async def fetch_weather() -> Weather:
    names = await run_command("shortcuts", "list", "--show-identifiers")
    # Adding it again leaves the old one with the same name, and then it can't be found by the name
    ids = re.findall(rf"^{re.escape(SHORTCUT)} \(([0-9A-F-]+)\)$", names, re.MULTILINE)
    if not ids:
        raise WeatherError("run with --setup-weather once to add the shortcut that gets it")
    errors = []
    for use_default in (False, True):
        for shortcut_id in ids:
            try:
                weather = parse(await run_shortcut(shortcut_id, use_default), datetime.now())
            except WeatherError as e:
                errors.append(str(e))
                continue
            if use_default:
                log.info("no weather at the current location, so it's of %s: %s", DEFAULT_LOCATION, describe(errors))
            return weather
    raise WeatherError(describe(errors))


def describe(errors: list[str]) -> str:
    return "; ".join(dict.fromkeys(errors))


async def run_shortcut(shortcut_id: str, use_default: bool) -> list[str]:
    """Returns the lines of its output, for the current location or the default one."""
    with tempfile.TemporaryDirectory(prefix="statuspanel-") as directory:
        output = Path(directory) / "output"
        command = ["shortcuts", "run", shortcut_id, "--output-path", str(output)]
        if use_default:
            input_file = Path(directory) / "input.txt"  # Any input will do
            input_file.write_text(DEFAULT_LOCATION)
            command += ["--input-path", str(input_file)]
        await run_command(*command)
        # Every line ends up in a file of its own, in no particular order
        files = output.iterdir() if output.is_dir() else [output] if output.exists() else []
        return [line for file in files for line in file.read_text().splitlines() if line.strip()]


def parse(lines: list[str], now: datetime) -> Weather:
    """One of the lines is about now, and the rest are the start and conditions of each of the next hours."""
    try:
        [(temperature, condition, wind)] = [line.split("|") for line in lines if line.count("|") == 2]
        hours = []
        for line in lines:
            if line.count("|") == 1:
                start, hour_condition = line.split("|")
                hours.append((datetime.fromisoformat(start).astimezone().replace(tzinfo=None), hour_condition))
        return Weather(
            temperature=round(parse_number(temperature)),
            condition=icon_of(condition, now),
            summary=summarize(condition, sorted(hour for hour in hours if hour[0] > now), now),
            wind=re.sub(r"\d+[.,]\d+", lambda match: str(round(parse_number(match[0]))), wind),
        )
    except ValueError:
        raise WeatherError(f"unexpected output of the shortcut: {lines[:3]}") from None


def parse_number(text: str) -> float:
    match = re.search(r"[-−]?\d+(?:[.,]\d+)?", text)
    if match is None:
        raise ValueError(f"no number in {text!r}")
    return float(match[0].replace("−", "-").replace(",", "."))


def icon_of(condition: str, now: datetime) -> str:
    if falling(condition):
        return "rain"
    if CLEAR.search(condition):
        return "sun" if 6 <= now.hour < 19 else "moon"
    return "cloud"


def falling(condition: str) -> str | None:
    return "Snow" if SNOW.search(condition) else "Rain" if RAIN.search(condition) else None


def summarize(condition: str, next_hours: list[tuple[datetime, str]], now: datetime) -> str:
    """When the rain stops or starts, or the condition if there's nothing to say about it."""
    if what := falling(condition):
        end = next((start for start, condition in next_hours if not falling(condition)), None)
        return f"{what} until {end:%H:%M}" if end is not None else condition
    for start, next_condition in next_hours:
        if (what := falling(next_condition)) and start - now <= RAIN_NOTICE:
            return f"{what} at {start:%H:%M}"
    return condition


# The shortcut


def set_up() -> None:
    """Opens the shortcut in the Shortcuts app, which asks whether to add it."""
    if sys.platform != "darwin":
        sys.exit("The weather is only available on macOS")
    # Not deleted, because it's opened in the background
    directory = Path(tempfile.mkdtemp(prefix="statuspanel-"))
    unsigned = directory / "unsigned.shortcut"
    unsigned.write_bytes(plistlib.dumps(build_shortcut(), fmt=plistlib.FMT_BINARY))
    signed = directory / f"{SHORTCUT}.shortcut"  # That's where the name comes from
    # The other mode is for sharing it with anyone, and needs iCloud
    subprocess.run(
        ["shortcuts", "sign", "--mode", "people-who-know-me", "--input", unsigned, "--output", signed], check=True
    )
    subprocess.run(["open", signed], check=True)
    print(f'Click "Add Shortcut" in the Shortcuts app, and keep its name: {SHORTCUT}. If there is an old one delete it')


def build_shortcut() -> dict:
    """Outputs the lines that `parse` expects, for the default location with any input or the current one without."""
    condition, loop, results = (str(uuid.uuid4()).upper() for _ in range(3))

    def action(name: str, **parameters: object) -> dict:
        return {"WFWorkflowActionIdentifier": f"is.workflow.actions.{name}", "WFWorkflowActionParameters": parameters}

    def output_of(action_id: str, name: str) -> dict:
        return {"Type": "ActionOutput", "OutputUUID": action_id, "OutputName": name}

    def detail(variable: dict, name: str, *formats: dict) -> dict:
        return {
            **variable, "Aggrandizements": [{"Type": "WFPropertyVariableAggrandizement", "PropertyName": name}, *formats]
        }

    def text(*parts: str | dict) -> dict:
        string, variables = "", {}
        for part in parts:
            if isinstance(part, dict):
                variables[f"{{{len(string)}, 1}}"] = part
                part = "\ufffc"
            string += part
        return {
            "Value": {"string": string, "attachmentsByRange": variables}, "WFSerializationType": "WFTextTokenString"
        }

    def attachment(variable: dict) -> dict:
        return {"Value": variable, "WFSerializationType": "WFTextTokenAttachment"}

    def get_weather(**parameters: object) -> list[dict]:
        """Keeps it in variables, because only one of the two branches runs."""
        current, forecast = (str(uuid.uuid4()).upper() for _ in range(2))
        return [
            action("weather.currentconditions", UUID=current, **parameters),
            action(
                "setvariable", WFVariableName="Now", WFInput=attachment(output_of(current, "Weather Conditions"))
            ),
            action("weather.forecast", UUID=forecast, WFWeatherForecastType="Hourly", **parameters),
            action(
                "setvariable", WFVariableName="Hours", WFInput=attachment(output_of(forecast, "Weather Conditions"))
            ),
        ]

    # Text isn't accepted as a location, only what choosing one in the Shortcuts app results in
    default_location = {
        "locationName": DEFAULT_LOCATION,
        "placemark": {
            "addressDictionary": {"Name": DEFAULT_LOCATION, "City": DEFAULT_LOCATION},
            "location": {
                **DEFAULT_COORDINATES, "altitude": 0.0, "horizontalAccuracy": 100.0, "verticalAccuracy": -1.0,
                "course": -1.0, "speed": -1.0, "timestamp": datetime(2026, 1, 1),
            },
            "region": {"center": DEFAULT_COORDINATES, "radius": 0.0, "identifier": DEFAULT_LOCATION},
        },
    }
    now = {"Type": "Variable", "VariableName": "Now"}
    hour = {"Type": "Variable", "VariableName": "Repeat Item"}
    iso_date = {
        "Type": "WFDateFormatVariableAggrandizement", "WFDateFormatStyle": "ISO 8601", "WFISO8601IncludeTime": True
    }
    return {
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowClientVersion": "9999",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4274264319, "WFWorkflowIconGlyphNumber": 59845},
        "WFWorkflowTypes": [],
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": ["WFStringContentItem", "WFGenericFileContentItem"],
        "WFWorkflowOutputContentItemClasses": ["WFStringContentItem"],
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowActions": [
            action(
                "conditional", GroupingIdentifier=condition, WFControlFlowMode=0, WFCondition=100,  # Has any value
                WFInput={"Type": "Variable", "Variable": attachment({"Type": "ExtensionInput"})},
            ),
            *get_weather(WFWeatherCustomLocation=default_location),
            action("conditional", GroupingIdentifier=condition, WFControlFlowMode=1),  # Otherwise
            *get_weather(),  # For the current location by default
            action("conditional", GroupingIdentifier=condition, WFControlFlowMode=2),
            action(
                "repeat.each", GroupingIdentifier=loop, WFControlFlowMode=0,
                WFInput=attachment({"Type": "Variable", "VariableName": "Hours"}),
            ),
            action(
                "gettext", UUID=str(uuid.uuid4()).upper(),
                WFTextActionText=text(detail(hour, "Date", iso_date), "|", detail(hour, "Condition")),
            ),
            action("repeat.each", UUID=results, GroupingIdentifier=loop, WFControlFlowMode=2),
            action("output", WFOutput=text(
                detail(now, "Temperature"), "|", detail(now, "Condition"), "|", detail(now, "Wind Speed"), "\n",
                output_of(results, "Repeat Results"),
            )),
        ],
    }
