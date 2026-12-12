import html
import re
from typing import Any

import httpx
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Select,
    Static,
)

BASE_URL = "https://registrationssb.ucr.edu/StudentRegistrationSsb/ssb"

DAY_MAP = [
    ("monday", "M"),
    ("tuesday", "T"),
    ("wednesday", "W"),
    ("thursday", "R"),
    ("friday", "F"),
    ("saturday", "S"),
    ("sunday", "U"),
]


def clean_html(raw: str | None) -> str:
    if not raw:
        return "None listed."
    text = html.unescape(raw).replace("\xa0", " ")
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li|tr)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    lines = [re.sub(r" {2,}", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    return "\n".join(lines) or "None listed."


def clean_prerequisites(raw: str | None) -> str:
    """Clean Banner's nested table HTML for prerequisites into compact readable lines."""
    if not raw:
        return "None listed."

    text = html.unescape(raw).replace("\xa0", " ")
    text = re.sub(r"[\r\n\t]+", " ", text)

    text = re.sub(r"</t[dh]>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(tr|p|div|li|h[1-6])>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)

    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = re.sub(r" {2,}", " ", raw_line).strip()
        line = re.sub(r"\(\s+", "(", line)
        line = re.sub(r"\s+\)", ")", line)
        line = re.sub(r"\s+([,.;:])", r"\1", line)
        if not line:
            continue

        if re.fullmatch(
            r"(Catalog Prerequisites|Area Prerequisites|Test Score or Prerequisite Error|Prerequisites):?",
            line,
            flags=re.IGNORECASE,
        ):
            header = line.rstrip(":")
            if cleaned_lines:
                cleaned_lines.append("")
            cleaned_lines.append(f"[bold cyan]{header}:[/bold cyan]")
        else:
            cleaned_lines.append(f"  {line}")

    return "\n".join(cleaned_lines).strip() or "None listed."


def format_time(hhmm: str | None) -> str:
    if not hhmm or len(hhmm) != 4 or not hhmm.isdigit():
        return ""
    hour = int(hhmm[:2])
    minute = hhmm[2:]
    suffix = "AM" if hour < 12 else "PM"
    display_hour = hour % 12 or 12
    return f"{display_hour}:{minute} {suffix}"


def format_days(mt: dict[str, Any]) -> str:
    days = "".join(code for key, code in DAY_MAP if mt.get(key))
    return days or "TBA"


def row_style_for_type(sched_type: str) -> str:
    """Return Rich text style based on Banner schedule type description."""
    normalized = sched_type.strip().lower()
    if "lecture" in normalized:
        return "bright_white"
    if "discussion" in normalized:
        return "grey58"
    if "laboratory" in normalized or normalized == "lab":
        return "green"
    if "practicum" in normalized:
        return "yellow"
    return "bright_blue"


class BannerClient:
    """Async client managing Banner 9 session state and class search APIs."""

    def __init__(self) -> None:
        self.client = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=20.0,
            follow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; UCR-TUI/1.0)",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        self.current_term: str | None = None

    async def get_terms(self) -> list[tuple[str, str]]:
        await self.client.get("/term/termSelection", params={"mode": "search"})
        resp = await self.client.get(
            "/classSearch/getTerms",
            params={"searchTerm": "", "offset": 1, "max": 25},
        )
        resp.raise_for_status()
        data = resp.json()
        return [(html.unescape(t["description"]), t["code"]) for t in data]

    async def select_term(self, term_code: str) -> None:
        resp = await self.client.post(
            "/term/search",
            params={"mode": "search"},
            data={"term": term_code},
        )
        resp.raise_for_status()
        self.current_term = term_code

    async def get_subjects(self, term_code: str) -> list[tuple[str, str]]:
        resp = await self.client.get(
            "/classSearch/get_subject",
            params={"term": term_code, "searchTerm": "", "offset": 1, "max": 500},
        )
        resp.raise_for_status()
        data = resp.json()
        subjects = []
        for s in data:
            code = s["code"]
            desc = html.unescape(s["description"])
            label = desc if desc.startswith(code) else f"{code} - {desc}"
            subjects.append((label, code))
        return subjects

    async def search_classes(
        self, term_code: str, subject: str, course_number: str = ""
    ) -> list[dict[str, Any]]:
        if self.current_term != term_code:
            await self.select_term(term_code)

        await self.client.post("/classSearch/resetDataForm")

        params: dict[str, Any] = {
            "txt_subject": subject,
            "txt_term": term_code,
            "startDatepicker": "",
            "endDatepicker": "",
            "pageOffset": 0,
            "pageMaxSize": 250,
            "sortColumn": "subjectDescription",
            "sortDirection": "asc",
        }
        if course_number.strip():
            params["txt_courseNumber"] = course_number.strip()

        resp = await self.client.get("/searchResults/searchResults", params=params)
        resp.raise_for_status()
        payload = resp.json()
        return payload.get("data") or []

    async def get_section_details(
        self, term_code: str, crn: str
    ) -> dict[str, str]:
        details: dict[str, str] = {}
        endpoints = {
            "description": ("/searchResults/getCourseDescription", clean_html),
            "prerequisites": ("/searchResults/getSectionPrerequisites", clean_prerequisites),
            "restrictions": ("/searchResults/getRestrictions", clean_html),
        }
        for key, (path, formatter) in endpoints.items():
            try:
                resp = await self.client.post(
                    path, data={"term": term_code, "courseReferenceNumber": crn}
                )
                if resp.status_code == 200:
                    details[key] = formatter(resp.text)
            except Exception:
                details[key] = "Unavailable"
        return details

    async def close(self) -> None:
        await self.client.aclose()


class UCRScheduleApp(App):
    TITLE = "UC Riverside — Banner Schedule of Classes"
    CSS = """
    Screen {
        layout: vertical;
    }

    #filter-bar {
        height: auto;
        padding: 1 1 0 1;
        background: $panel;
        border-bottom: solid $primary;
    }

    #term-select {
        width: 34;
        margin-right: 1;
    }

    #subject-select {
        width: 42;
        margin-right: 1;
    }

    #course-input {
        width: 24;
        margin-right: 1;
    }

    #search-btn {
        width: 14;
    }

    #status-bar {
        height: 1;
        padding: 0 2;
        background: $surface-darken-1;
        color: $text-muted;
    }

    #results-table {
        height: 1fr;
        border-bottom: heavy $accent;
    }

    #details-pane {
        height: 1fr;
        padding: 1 2;
        background: $surface;
    }

    #details-content {
        width: 100%;
    }
    """

    BINDINGS = [
        ("q", "quit", "Quit"),
        ("r", "trigger_search", "Refresh Search"),
        ("/", "focus_course", "Filter Course #"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.banner = BannerClient()
        self.sections: dict[str, dict[str, Any]] = {}
        self.extra_cache: dict[tuple[str, str], dict[str, str]] = {}
        self._initializing = True

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="filter-bar"):
            yield Select([], prompt="Loading terms...", id="term-select")
            yield Select([], prompt="Loading subjects...", id="subject-select")
            yield Input(placeholder="Course # (e.g. 101)", id="course-input")
            yield Button("Search", variant="primary", id="search-btn")
        yield Label("Connecting to UCR Banner...", id="status-bar")
        yield DataTable(id="results-table", cursor_type="row")
        with VerticalScroll(id="details-pane"):
            yield Static(
                "Select a class above to inspect instructor, meetings, seats, and prerequisites.",
                id="details-content",
            )
        yield Footer()

    async def on_mount(self) -> None:
        table = self.query_one("#results-table", DataTable)
        table.add_columns(
            "CRN",
            "Course",
            "Sec",
            "Title",
            "Type",
            "Instructor",
            "Schedule",
            "Seats",
            "Waitlist",
        )
        self.initialize_banner()

    @work(exclusive=True)
    async def initialize_banner(self) -> None:
        status = self.query_one("#status-bar", Label)
        term_select = self.query_one("#term-select", Select)
        subject_select = self.query_one("#subject-select", Select)

        try:
            terms = await self.banner.get_terms()
            if not terms:
                status.update("No terms returned by UCR Banner.")
                return

            term_select.set_options(terms)
            latest_term = terms[0][1]
            term_select.value = latest_term
            term_select.allow_blank = False

            await self.banner.select_term(latest_term)
            subjects = await self.banner.get_subjects(latest_term)
            subject_select.set_options(subjects)

            subject_codes = {code for _, code in subjects}
            if "BIEN" in subject_codes:
                subject_select.value = "BIEN"
            elif subjects:
                subject_select.value = subjects[0][1]
            subject_select.allow_blank = False

            self._initializing = False
            self.run_search()
        except Exception as exc:
            status.update(f"Initialization error: {exc}")

    @on(Select.Changed, "#term-select")
    def handle_term_change(self, event: Select.Changed) -> None:
        if self._initializing or event.value in (Select.BLANK, None):
            return
        self.reload_subjects_and_search(str(event.value))

    @work(exclusive=True)
    async def reload_subjects_and_search(self, term_code: str) -> None:
        status = self.query_one("#status-bar", Label)
        subject_select = self.query_one("#subject-select", Select)
        current_subj = subject_select.value

        status.update(f"Switching to term {term_code}...")
        try:
            await self.banner.select_term(term_code)
            subjects = await self.banner.get_subjects(term_code)
            self._initializing = True
            subject_select.allow_blank = True
            subject_select.set_options(subjects)
            subject_codes = {code for _, code in subjects}
            if current_subj in subject_codes:
                subject_select.value = current_subj
            elif "BIEN" in subject_codes:
                subject_select.value = "BIEN"
            elif subjects:
                subject_select.value = subjects[0][1]
            subject_select.allow_blank = False
            self._initializing = False
            self.run_search()
        except Exception as exc:
            self._initializing = False
            status.update(f"Error loading term {term_code}: {exc}")

    @on(Select.Changed, "#subject-select")
    def handle_subject_change(self, event: Select.Changed) -> None:
        if self._initializing or event.value in (Select.BLANK, None):
            return
        self.run_search()

    @on(Button.Pressed, "#search-btn")
    @on(Input.Submitted, "#course-input")
    def action_trigger_search(self) -> None:
        if not self._initializing:
            self.run_search()

    def action_focus_course(self) -> None:
        self.query_one("#course-input", Input).focus()

    @work(exclusive=True)
    async def run_search(self) -> None:
        term_val = self.query_one("#term-select", Select).value
        subj_val = self.query_one("#subject-select", Select).value
        course_num = self.query_one("#course-input", Input).value

        if term_val in (Select.BLANK, None) or subj_val in (Select.BLANK, None):
            return

        term_code = str(term_val)
        subject = str(subj_val)
        status = self.query_one("#status-bar", Label)
        table = self.query_one("#results-table", DataTable)
        details = self.query_one("#details-content", Static)

        query_label = f"{subject} {course_num}".strip()
        status.update(f"Searching {query_label} in term {term_code}...")

        try:
            results = await self.banner.search_classes(term_code, subject, course_num)
        except Exception as exc:
            status.update(f"Search failed: {exc}")
            return

        table.clear()
        self.sections.clear()

        if not results:
            status.update(f"0 sections found for {query_label}.")
            details.update(f"[b]No classes found[/b] for [cyan]{query_label}[/cyan] in term {term_code}.")
            return

        for sec in results:
            crn = str(sec.get("courseReferenceNumber", ""))
            self.sections[crn] = sec

            course_str = f"{sec.get('subject', '')} {sec.get('courseNumber', '')}"
            sec_num = str(sec.get("sequenceNumber", ""))
            title = html.unescape(sec.get("courseTitle", ""))
            sched_type = html.unescape(sec.get("scheduleTypeDescription", ""))

            faculty = sec.get("faculty") or []
            primary = next(
                (f for f in faculty if f.get("primaryIndicator")),
                faculty[0] if faculty else None,
            )
            instructor = html.unescape(primary["displayName"]) if primary else "TBA"

            meetings = sec.get("meetingsFaculty") or []
            sched_parts = []
            for m in meetings:
                mt = m.get("meetingTime") or {}
                days = format_days(mt)
                b_time = format_time(mt.get("beginTime"))
                e_time = format_time(mt.get("endTime"))
                time_range = f"{b_time}-{e_time}" if b_time and e_time else "TBA"
                sched_parts.append(f"{days} {time_range}")
            schedule_summary = "; ".join(sched_parts) if sched_parts else "TBA"

            seats_avail = sec.get("seatsAvailable", 0)
            max_enroll = sec.get("maximumEnrollment", 0)
            wait_avail = sec.get("waitAvailable", 0)
            wait_cap = sec.get("waitCapacity", 0)

            seats_str = f"{seats_avail}/{max_enroll}"
            wait_str = f"{wait_avail}/{wait_cap}" if wait_cap else "-"

            style = row_style_for_type(sched_type)
            cells = [
                crn,
                course_str,
                sec_num,
                title,
                sched_type,
                instructor,
                schedule_summary,
                seats_str,
                wait_str,
            ]
            styled_row = [Text(val, style=style) for val in cells]
            if seats_avail == 0:
                # When a class is full, color the seat count red.
                styled_row[7].style = "red"
            table.add_row(*styled_row, key=crn)

        status.update(f"Showing {len(results)} section(s) for {query_label}.")
        first_crn = str(results[0].get("courseReferenceNumber", ""))
        self.render_section_details(term_code, first_crn)

    @on(DataTable.RowHighlighted, "#results-table")
    def handle_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key is None or event.row_key.value is None:
            return
        term_val = self.query_one("#term-select", Select).value
        if term_val in (Select.BLANK, None):
            return
        self.render_section_details(str(term_val), str(event.row_key.value))

    @work(exclusive=True)
    async def render_section_details(self, term_code: str, crn: str) -> None:
        sec = self.sections.get(crn)
        if not sec:
            return

        details_widget = self.query_one("#details-content", Static)
        details_widget.update(self._build_details_markup(sec, extra=None))

        cache_key = (term_code, crn)
        if cache_key not in self.extra_cache:
            self.extra_cache[cache_key] = await self.banner.get_section_details(term_code, crn)

        table = self.query_one("#results-table", DataTable)
        if table.row_count > 0:
            current_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
            if current_key and str(current_key.value) == crn:
                details_widget.update(
                    self._build_details_markup(sec, extra=self.extra_cache[cache_key])
                )

    def _build_details_markup(
        self, sec: dict[str, Any], extra: dict[str, str] | None
    ) -> str:
        subject = sec.get("subject", "")
        course_num = sec.get("courseNumber", "")
        seq = sec.get("sequenceNumber", "")
        crn = sec.get("courseReferenceNumber", "")
        title = html.unescape(sec.get("courseTitle", ""))
        term_desc = html.unescape(sec.get("termDesc", ""))
        campus = html.unescape(sec.get("campusDescription", ""))
        sched_type = html.unescape(sec.get("scheduleTypeDescription", ""))
        part_of_term = html.unescape(sec.get("partOfTermDescription", ""))
        units = sec.get("creditHours") or sec.get("creditHourLow") or "N/A"
        status_desc = "Open" if sec.get("openSection") else "Closed"

        # Enrollment & Waitlist
        enroll = sec.get("enrollment", 0)
        max_enroll = sec.get("maximumEnrollment", 0)
        seats_avail = sec.get("seatsAvailable", 0)
        wait_count = sec.get("waitCount", 0)
        wait_cap = sec.get("waitCapacity", 0)
        wait_avail = sec.get("waitAvailable", 0)

        # Instructors
        faculty = sec.get("faculty") or []
        if faculty:
            fac_lines = []
            for f in faculty:
                name = html.unescape(f.get("displayName", "Unknown"))
                email = f.get("emailAddress") or "no email listed"
                role = " (Primary)" if f.get("primaryIndicator") else ""
                fac_lines.append(f"  • {name}{role} — [cyan]{email}[/cyan]")
            fac_block = "\n".join(fac_lines)
        else:
            fac_block = "  • To Be Announced (TBA)"

        # Meeting Times & Locations
        meetings = sec.get("meetingsFaculty") or []
        if meetings:
            meet_lines = []
            for m in meetings:
                mt = m.get("meetingTime") or {}
                days = format_days(mt)
                b_time = format_time(mt.get("beginTime"))
                e_time = format_time(mt.get("endTime"))
                time_str = f"{b_time} - {e_time}" if b_time and e_time else "Time TBA"

                bldg = html.unescape(
                    mt.get("buildingDescription") or mt.get("building") or "Building TBA"
                )
                room = mt.get("room") or "TBA"
                start_dt = mt.get("startDate") or ""
                end_dt = mt.get("endDate") or ""
                m_type = mt.get("meetingTypeDescription") or sched_type

                meet_lines.append(
                    f"  • [{m_type}] [bold]{days}[/bold] {time_str} | "
                    f"Location: [green]{bldg}, Room {room}[/green] ({start_dt} – {end_dt})"
                )
            meet_block = "\n".join(meet_lines)
        else:
            meet_block = "  • No scheduled meeting times."

        # Extra endpoints (Catalog Description, Prerequisites, Restrictions)
        if extra is None:
            extra_block = "[dim]Loading course description, prerequisites, and restrictions...[/dim]"
        else:
            desc = extra.get("description") or "None."
            prereqs = extra.get("prerequisites") or "None."
            restr = extra.get("restrictions") or "None."
            extra_block = (
                f"[bold underline]Course Description[/bold underline]\n{desc}\n\n"
                f"[bold underline]Prerequisites[/bold underline]\n{prereqs}\n\n"
                f"[bold underline]Restrictions[/bold underline]\n{restr}"
            )

        return (
            f"[bold yellow]{subject} {course_num} - {seq}: {title}[/bold yellow]  "
            f"[dim](CRN: {crn} | {term_desc})[/dim]\n"
            f"[bold]Status:[/bold] {status_desc}  |  "
            f"[bold]Type:[/bold] {sched_type}  |  "
            f"[bold]Units:[/bold] {units}  |  "
            f"[bold]Campus:[/bold] {campus} ({part_of_term})\n"
            f"[bold]Seats:[/bold] {seats_avail} open ({enroll}/{max_enroll} enrolled)  |  "
            f"[bold]Waitlist:[/bold] {wait_avail} open ({wait_count}/{wait_cap} waitlisted)\n\n"
            f"[bold underline]Instructor(s)[/bold underline]\n{fac_block}\n\n"
            f"[bold underline]Meeting Times & Locations[/bold underline]\n{meet_block}\n\n"
            f"{extra_block}"
        )

    async def on_unmount(self) -> None:
        await self.banner.close()


def main() -> None:
    """Run the UCR Schedule TUI application."""
    app = UCRScheduleApp()
    app.run()


if __name__ == "__main__":
    main()