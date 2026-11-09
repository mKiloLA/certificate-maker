from datetime import date, datetime, time, timedelta
import re
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import load_workbook
from certificate_maker.src.data.ref import states_dict, new_york_approvals
import logging

from certificate_maker.src.exception_types import (
    MasterListMissingHours,
    IncorrectWebinarTitle,
    IncorrectDateTimeFormat,
    MissingWebinarSchedule,
)

EASTERN = ZoneInfo("America/New_York")
CENTRAL = ZoneInfo("America/Chicago")


class CleClass:
    """Class to represent one class that an attorney can attend."""

    def __init__(self, cle_name: str, cle_date: date) -> None:
        self.__cle_name = cle_name
        self.__cle_date = cle_date
        self.__approvals = {}
        self.__start_time: datetime | None = None
        self.__end_time: datetime | None = None
        self.__breaks: list[list[datetime]] = []

    @property
    def cle_name(self) -> str:
        return self.__cle_name

    @cle_name.setter
    def cle_name(self, cle_name: str) -> None:
        self.__cle_name = cle_name

    @property
    def cle_date(self) -> date:
        return self.__cle_date

    @cle_date.setter
    def cle_date(self, cle_date: date) -> None:
        self.__cle_date = cle_date

    @property
    def approvals(self) -> dict[str, list[Any]]:
        return self.__approvals

    @approvals.setter
    def approvals(self, approvals: dict[str, list[Any]]) -> None:
        self.__approvals = approvals

    @property
    def start_time(self) -> datetime | None:
        return self.__start_time

    @property
    def end_time(self) -> datetime | None:
        return self.__end_time

    @property
    def breaks(self) -> list[list[datetime]]:
        return self.__breaks

    @property
    def scheduled_duration(self) -> timedelta:
        if self.__start_time is None or self.__end_time is None:
            raise MissingWebinarSchedule(self.cle_name)
        return (
            self.__end_time
            - self.__start_time
            - sum((end - start for start, end in self.__breaks), timedelta())
        )

    def get_approvals(self, cle_master_list_path: str) -> None:
        """Get all approved instances of the class."""
        wb = load_workbook(filename=cle_master_list_path)
        self.__load_schedule(wb)
        break_values = []
        for sheet in wb:
            header_row = _find_header(
                sheet,
                {"course title", "webinar date", "course number", "hours/minutes"},
            )
            if header_row is None:
                continue
            header_index, headers = header_row
            title_index = headers["course title"]
            date_index = headers["webinar date"]
            course_number_index = headers["course number"]
            hours_index = headers["hours/minutes"]
            breaks_index = headers.get("breaks")

            for row in sheet.iter_rows(min_row=header_index + 2, values_only=True):
                if not _matches_webinar(row, title_index, date_index, self):
                    continue
                state_abbreviation = sheet.title[:2]
                if state_abbreviation in states_dict:
                    self.approvals[states_dict[state_abbreviation]] = [
                        row[course_number_index],
                        row[hours_index],
                    ]
                if breaks_index is not None and row[breaks_index] not in (None, ""):
                    break_values.append(str(row[breaks_index]).strip())

        self.__load_breaks(break_values)
        if self.__approvals:
            self.__approved_jurisdictions()
            self.__parse_credit_type()
        else:
            logging.error(
                f"There are no CLEs matching `{self.cle_name}`. Please make sure the webinar has the correct title."
            )
            raise IncorrectWebinarTitle(self.cle_name)

    def __load_schedule(self, workbook: Any) -> None:
        if "Zoom URLs" not in workbook.sheetnames:
            raise MissingWebinarSchedule(self.cle_name)

        sheet = workbook["Zoom URLs"]
        header_row = _find_header(sheet, {"course name", "date", "times"})
        if header_row is None:
            raise MissingWebinarSchedule(self.cle_name)

        header_index, headers = header_row
        entries = [
            row[headers["times"]]
            for row in sheet.iter_rows(min_row=header_index + 2, values_only=True)
            if _matches_webinar(row, headers["course name"], headers["date"], self)
            and row[headers["times"]] not in (None, "")
        ]
        if not entries:
            raise MissingWebinarSchedule(
                f"{self.cle_name} on {self.cle_date:%B %d, %Y}"
            )

        parsed_ranges = {_parse_time_range(value, self.cle_date) for value in entries}
        if len(parsed_ranges) != 1:
            raise IncorrectDateTimeFormat(
                f"conflicting webinar times for {self.cle_name}"
            )

        eastern_start, eastern_end = parsed_ranges.pop()
        self.__start_time = _to_central(eastern_start)
        self.__end_time = _to_central(eastern_end)

    def __load_breaks(self, break_values: list[str]) -> None:
        if self.__start_time is None or self.__end_time is None:
            raise MissingWebinarSchedule(self.cle_name)

        eastern_start = self.__start_time.replace(tzinfo=CENTRAL).astimezone(EASTERN)
        eastern_end = self.__end_time.replace(tzinfo=CENTRAL).astimezone(EASTERN)
        parsed_breaks = {
            tuple(
                tuple(period)
                for period in _parse_breaks(
                    value,
                    self.cle_date,
                    eastern_start.replace(tzinfo=None),
                    eastern_end.replace(tzinfo=None),
                )
            )
            for value in break_values
        }
        nonempty_breaks = {periods for periods in parsed_breaks if periods}
        if len(nonempty_breaks) > 1:
            raise IncorrectDateTimeFormat(
                f"conflicting webinar breaks for {self.cle_name}"
            )

        if nonempty_breaks:
            eastern_breaks = next(iter(nonempty_breaks))
            self.__breaks = [
                [_to_central(start), _to_central(end)] for start, end in eastern_breaks
            ]
            self.__breaks.sort(key=lambda period: period[0])
            if any(
                self.__breaks[index][0] < self.__breaks[index - 1][1]
                for index in range(1, len(self.__breaks))
            ):
                raise IncorrectDateTimeFormat(
                    f"overlapping webinar breaks for {self.cle_name}"
                )

    def __approved_jurisdictions(self) -> None:
        """Add states that are approved because of other approved states."""
        for key in self.approvals:
            if key in new_york_approvals:
                self.approvals["New York"] = ["N/A", self.approvals[key][1]]
                self.approvals["New Jersey"] = ["N/A", self.approvals[key][1]]
                break

    def __parse_credit_type(self) -> None:
        """Split the types of credit into readable format."""
        for key in self.approvals:
            total_hours = 0
            parsed_credits = []
            if self.approvals[key][1] is not None:
                credit_list = self.approvals[key][1].split("/")
            course_number = self.approvals[key][0]
            for index, hour in enumerate(credit_list):
                if "T" in hour:
                    total_hours = hour[:-1]
                else:
                    parsed_credits.append(hour)
            self.approvals[key] = [
                course_number,
                total_hours,
                ", ".join(parsed_credits),
            ]
            if total_hours == 0:
                logging.error(
                    f"Check Master CLE List: CLE list is missing total hours in `{key}`."
                )
                raise MasterListMissingHours(key)


def _find_header(
    sheet: Any, required_columns: set[str]
) -> tuple[int, dict[str, int]] | None:
    for row_index, row in enumerate(sheet.iter_rows(values_only=True)):
        headers = {
            str(value).strip().casefold(): column_index
            for column_index, value in enumerate(row)
            if value is not None
        }
        if required_columns.issubset(headers):
            return row_index, headers
    return None


def _matches_webinar(
    row: tuple[Any, ...],
    title_index: int,
    date_index: int,
    cle_class: CleClass,
) -> bool:
    if len(row) <= max(title_index, date_index):
        return False
    row_date = row[date_index]
    return (
        isinstance(row[title_index], str)
        and row[title_index].strip() == cle_class.cle_name
        and isinstance(row_date, (date, datetime))
        and (row_date.date() if isinstance(row_date, datetime) else row_date)
        == cle_class.cle_date
    )


def _parse_time_range(value: Any, event_date: date) -> tuple[datetime, datetime]:
    match = re.fullmatch(r"\s*(.+?)\s*[-–—]\s*(.+?)\s*", str(value))
    if match is None:
        raise IncorrectDateTimeFormat(str(value))

    starts = _time_candidates(match.group(1))
    ends = _time_candidates(match.group(2))
    ranges = [
        (datetime.combine(event_date, start), datetime.combine(event_date, end))
        for start in starts
        for end in ends
        if end > start
    ]
    if len(ranges) != 1:
        raise IncorrectDateTimeFormat(str(value))
    return ranges[0]


def _time_candidates(value: str) -> list[time]:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*([ap]\.?m\.?)?\s*", value, re.I)
    if match is None:
        raise IncorrectDateTimeFormat(value)

    hour = int(match.group(1))
    minute = int(match.group(2))
    meridiem = (match.group(3) or "").replace(".", "").casefold()
    if minute > 59:
        raise IncorrectDateTimeFormat(value)
    if meridiem:
        if not 1 <= hour <= 12:
            raise IncorrectDateTimeFormat(value)
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
        return [time(hour, minute)]
    if hour > 23:
        raise IncorrectDateTimeFormat(value)
    if hour == 0 or hour > 12:
        return [time(hour, minute)]
    return [time(hour % 12, minute), time(hour % 12 + 12, minute)]


def _parse_breaks(
    value: str, event_date: date, schedule_start: datetime, schedule_end: datetime
) -> list[list[datetime]]:
    if value.strip().casefold() in {"", "n/a", "none", "no breaks"}:
        return []

    breaks = []
    for break_value in value.split(","):
        match = re.fullmatch(r"\s*(.+?)\s*[-–—]\s*(.+?)\s*", break_value)
        if match is None:
            raise IncorrectDateTimeFormat(break_value)
        ranges = [
            (datetime.combine(event_date, start), datetime.combine(event_date, end))
            for start in _time_candidates(match.group(1))
            for end in _time_candidates(match.group(2))
            if datetime.combine(event_date, start) >= schedule_start
            and datetime.combine(event_date, end) <= schedule_end
            and end > start
        ]
        if len(ranges) != 1:
            raise IncorrectDateTimeFormat(break_value)
        breaks.append(list(ranges[0]))
    return breaks


def _to_central(value: datetime) -> datetime:
    return value.replace(tzinfo=EASTERN).astimezone(CENTRAL).replace(tzinfo=None)
