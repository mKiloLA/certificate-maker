from datetime import date, datetime
import pandas as pd
import csv
import logging

from certificate_maker.src.data.attorney import Attorney
from certificate_maker.src.data.cle_class import CleClass
from certificate_maker.src.exception_types import (
    IncorrectDateTimeFormat,
    MissingAttendeeDetails,
    MissingWebinarSchedule,
    MissingZoomEventDetails,
)


class Webinar:
    """Class to define one webinar event."""

    def __init__(self, zoom_path: str, cle_master_list_path: str) -> None:
        """Initialize webinar event.

        Args:
            attendees: List[Attorney], list of attorneys that attended
            cle_class: CleClass, the class that was presented at webinar
            event_date: DateTime, date of the webinar
        """
        self.__attendees = []
        self.__cle_class: CleClass | None = None
        self.__start_time: datetime | None = None
        self.__end_time: datetime | None = None
        self.__breaks: list[list[datetime]] = []
        self.__skipped_attendees: list[str] = []

        self.parse_zoom_data(zoom_path, cle_master_list_path)

    @property
    def attendees(self) -> list[Attorney]:
        return self.__attendees

    @attendees.setter
    def attendees(self, attendees: list[Attorney]) -> None:
        self.__attendees = attendees

    @property
    def cle_class(self) -> CleClass | None:
        return self.__cle_class

    @cle_class.setter
    def cle_class(self, cle_class: CleClass) -> None:
        self.__cle_class = cle_class

    @property
    def start_time(self) -> datetime | None:
        return self.__start_time

    @start_time.setter
    def start_time(self, start_time: datetime) -> None:
        self.__start_time = start_time

    @property
    def end_time(self) -> datetime | None:
        return self.__end_time

    @end_time.setter
    def end_time(self, end_time: datetime) -> None:
        self.__end_time = end_time

    @property
    def breaks(self) -> list[list[datetime]]:
        return self.__breaks

    @breaks.setter
    def breaks(self, breaks: list[list[datetime]]) -> None:
        self.__breaks = breaks

    @property
    def skipped_attendees(self) -> list[str]:
        return self.__skipped_attendees

    def add_attendee(self, attorney: Attorney) -> None:
        """Add an attendee to attorney list"""
        self.__attendees.append(attorney)

    def get_attendee(self, attorney: Attorney) -> Attorney | None:
        """Get an attendee given an attorney."""
        for attendee in self.attendees:
            if attorney == attendee:
                return attendee
        return None

    def __build_attendence_roster(self, zoom_data: pd.DataFrame) -> None:
        """Return all attorneys in list."""
        zoom_data = zoom_data.reset_index()
        for _, attorney in zoom_data.iterrows():
            new_attorney = Attorney(
                first_name=str(attorney["First Name"]).strip(),
                last_name=str(attorney["Last Name"]).strip(),
                email=str(attorney["Email"]).strip(),
                times=[
                    string_to_datetime(str(attorney["Join Time"])),
                    string_to_datetime(str(attorney["Leave Time"])),
                ],
                # CHANGE
                state=[
                    str(attorney["Bar State #1"]).strip(),
                    str(attorney["Bar State #2"]).strip(),
                    str(attorney["Bar State #3"]).strip(),
                ],
                bar_number=[
                    str(attorney["Bar Number #1"]).strip(),
                    str(attorney["Bar Number #2"]).strip(),
                    str(attorney["Bar Number #3"]).strip(),
                ],
                phone_number=str(attorney["Phone"]).strip(),
            )

            if new_attorney in self.__attendees:
                old_attorney = self.get_attendee(new_attorney)
                assert old_attorney is not None
                if (
                    not old_attorney.has_valid_bar_profile()
                    and new_attorney.has_valid_bar_profile()
                ):
                    old_attorney.states = new_attorney.states.copy()
                    old_attorney.bar_numbers = new_attorney.bar_numbers.copy()
                else:
                    old_states = old_attorney.states.copy()
                    old_bar_numbers = old_attorney.bar_numbers.copy()
                    for index, (state, bar_number) in enumerate(
                        zip(new_attorney.states, new_attorney.bar_numbers)
                    ):
                        if (
                            index < len(old_states)
                            and _is_blank_profile_value(old_states[index])
                            and not _is_blank_profile_value(state)
                        ):
                            old_states[index] = state
                            old_bar_numbers[index] = bar_number
                    old_attorney.states = old_states
                    old_attorney.bar_numbers = old_bar_numbers
                old_attorney.add_time(
                    [
                        string_to_datetime(str(attorney["Join Time"])),
                        string_to_datetime(str(attorney["Leave Time"])),
                    ]
                )
            else:
                self.add_attendee(new_attorney)

    def parse_zoom_data(self, zoom_file_path: str, cle_master_list_path: str) -> None:
        """Load the original Zoom attendance report and master webinar schedule."""
        with open(zoom_file_path, "r", encoding="utf-8-sig", newline="") as zoom_reader:
            rows = list(csv.reader(zoom_reader))

        cle_name, cle_date = _get_zoom_event_details(rows)
        attendee_header_index = _get_attendee_header_index(rows)
        zoom_data = pd.read_csv(
            zoom_file_path,
            skiprows=attendee_header_index,
            index_col=False,
            encoding="utf-8-sig",
        )
        if not isinstance(zoom_data, pd.DataFrame):
            raise TypeError("Zoom attendee data did not load as a table.")
        required_columns = {
            "Attended",
            "First Name",
            "Last Name",
            "Email",
            "Phone",
            "Join Time",
            "Leave Time",
            "Bar State #1",
            "Bar Number #1",
            "Bar State #2",
            "Bar Number #2",
            "Bar State #3",
            "Bar Number #3",
        }
        missing_columns = required_columns.difference(zoom_data.columns)
        if missing_columns:
            raise MissingAttendeeDetails(", ".join(sorted(missing_columns)))

        attended_data = zoom_data[zoom_data["Attended"] == "Yes"]
        if not isinstance(attended_data, pd.DataFrame):
            raise TypeError("Filtered Zoom attendee data did not load as a table.")
        zoom_data = attended_data.copy()
        zoom_data.drop(
            columns=[
                "User Name (Original Name)",
                "Registration Time",
                "Approval Status",
                "Time in Session (minutes)",
                "Is Guest",
                "Country/Region Name",
            ],
            inplace=True,
            errors="ignore",
        )

        self.__build_attendence_roster(zoom_data)

        cle_class = CleClass(cle_name, cle_date)
        cle_class.get_approvals(cle_master_list_path)
        self.cle_class = cle_class
        start_time = cle_class.start_time
        end_time = cle_class.end_time
        if start_time is None or end_time is None:
            raise MissingWebinarSchedule(cle_name)
        self.start_time = start_time
        self.end_time = end_time
        self.breaks = cle_class.breaks

        # for each attendee, calculate their time in class
        attendees_with_profiles = []
        for person in self.attendees:
            if not person.has_valid_bar_profile():
                self.__skipped_attendees.append(person.name)
                logging.warning(
                    "Skipping attendee `%s`: no valid bar state and bar number were found in the Zoom report.",
                    person.name,
                )
                continue

            person.adjust_for_start(start_time)
            person.adjust_for_end(end_time)
            person.remove_dead_time()
            person.prune_time_list()
            person.adjust_for_breaks(self.breaks)
            person.adjust_for_start(start_time)
            person.adjust_for_end(end_time)
            person.remove_dead_time()
            person.get_total_time()
            person.parse_bar_numbers()
            person.parse_states()
            attendees_with_profiles.append(person)
        self.attendees = attendees_with_profiles


def _get_zoom_event_details(rows: list[list[str]]) -> tuple[str, date]:
    for index, row in enumerate(rows):
        if not row or row[0].strip() != "Topic":
            continue
        for event_row in rows[index + 1 :]:
            if len(event_row) < 3 or not event_row[0].strip():
                continue
            event_date = _parse_datetime(event_row[2])
            if event_date is not None:
                return event_row[0].strip(), event_date.date()
    raise MissingZoomEventDetails


def _get_attendee_header_index(rows: list[list[str]]) -> int:
    for index, row in enumerate(rows):
        if not row or row[0].strip() != "Attendee Details":
            continue
        for header_index in range(index + 1, len(rows)):
            header = {value.strip() for value in rows[header_index] if value}
            if {
                "Attended",
                "First Name",
                "Last Name",
                "Join Time",
                "Leave Time",
            } <= header:
                return header_index
        break
    raise MissingAttendeeDetails("Attendee Details table was not found")


_DATETIME_FORMATS = (
    "%m/%d/%Y %H:%M",
    "%b %d, %Y %I:%M %p",
    "%b %d, %Y %H:%M",
    "%m/%d/%Y %H:%M %p",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%y %H:%M %p",
    "%m/%d/%y %H:%M",
    "%b %d, %Y %H:%M:%S",
    "%b %d, %Y %I:%M:%S",
)


def _parse_datetime(value: str) -> datetime | None:
    for timestamp_format in _DATETIME_FORMATS:
        try:
            return datetime.strptime(value, timestamp_format).replace(
                second=0, microsecond=0
            )
        except ValueError:
            continue
    return None


def _is_blank_profile_value(value: str) -> bool:
    return value.strip().casefold() in {"", "nan"}


def string_to_datetime(time: str) -> datetime:
    """Parse a Zoom timestamp using the supported export formats."""
    parsed_time = _parse_datetime(time)
    if parsed_time is not None:
        return parsed_time
    logging.error(f"Failed to parse time information for `{time}`.")
    raise IncorrectDateTimeFormat(time)
