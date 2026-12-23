"""The weather of macOS at the current location. There is none on other systems.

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

log = logging.getLogger("desk.weather")

SHORTCUT = "Status Panel Weather"

REFRESH_INTERVAL = 10 * 60
RETRY_INTERVAL = 60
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
    while True:
        try:
            data.weather = await fetch_weather()
            last_error = ""
        except (WeatherError, OSError) as e:
            data.weather = None
            if str(e) != last_error:
                last_error = str(e)
                log.warning("no weather, so it's hidden: %s", e)
        await asyncio.sleep(RETRY_INTERVAL if data.weather is None else REFRESH_INTERVAL)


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
    error = WeatherError("run with --setup-weather once to add the shortcut that gets it")
    for shortcut_id in ids:
        try:
            return parse(await run_shortcut(shortcut_id), datetime.now())
        except WeatherError as e:
            error = e
    raise error


async def run_shortcut(shortcut_id: str) -> list[str]:
    """Returns the lines of its output."""
    with tempfile.TemporaryDirectory(prefix="statuspanel-") as directory:
        output = Path(directory) / "output"
        await run_command("shortcuts", "run", shortcut_id, "--output-path", str(output))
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
    """Outputs the lines that `parse` expects."""
    current, forecast, loop, results = (str(uuid.uuid4()).upper() for _ in range(4))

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

    now = output_of(current, "Weather Conditions")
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
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowOutputContentItemClasses": ["WFStringContentItem"],
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowActions": [
            # Both are for the current location by default
            action("weather.currentconditions", UUID=current),
            action("weather.forecast", UUID=forecast, WFWeatherForecastType="Hourly"),
            action(
                "repeat.each", GroupingIdentifier=loop, WFControlFlowMode=0,
                WFInput={
                    "Value": output_of(forecast, "Weather Conditions"), "WFSerializationType": "WFTextTokenAttachment"
                },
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
