import argparse
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from dotenv import load_dotenv
from playwright.sync_api import Dialog, Locator, Page, TimeoutError as PlaywrightTimeoutError, sync_playwright


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("ffcs_bot")


class SessionExpiredError(Exception):
    """Raised when the portal redirects back to login or expires the session."""


@dataclass(frozen=True)
class Config:
    portal_url: str
    portal_user: str
    portal_pass: str
    target_course: str
    target_faculty: str
    target_slot: str
    room_number: str


@dataclass(frozen=True)
class SeatRow:
    slot: str
    venue: str
    faculty: str
    seats: int
    row_locator: Locator


def load_config() -> Config:
    """Load and validate required settings from .env."""
    load_dotenv()

    required_keys = [
        "PORTAL_URL",
        "PORTAL_USER",
        "PORTAL_PASS",
        "TARGET_COURSE",
        "TARGET_FACULTY",
        "TARGET_SLOT",
    ]
    missing = [key for key in required_keys if not os.getenv(key, "").strip()]
    if missing:
        raise ValueError(f"Missing required environment variables in .env: {', '.join(missing)}")

    return Config(
        portal_url=os.environ["PORTAL_URL"].strip(),
        portal_user=os.environ["PORTAL_USER"].strip(),
        portal_pass=os.environ["PORTAL_PASS"].strip(),
        target_course=os.environ["TARGET_COURSE"].strip(),
        target_faculty=os.environ["TARGET_FACULTY"].strip(),
        target_slot=os.environ["TARGET_SLOT"].strip(),
        room_number=os.getenv("ROOM_NUMBER", "").strip(),
    )


def normalize_text(value: str) -> str:
    """Normalize whitespace and casing for reliable table matching."""
    return re.sub(r"\s+", " ", value).strip().upper()


def is_login_screen_visible(page: Page) -> bool:
    """Return True when the login form is currently visible."""
    try:
        return page.locator("#studLogin, #loginButton").first.is_visible()
    except Exception:
        return False


def check_session_expired(page: Page, allow_login_url: bool = False) -> None:
    """Raise SessionExpiredError if the portal returned to login or expired the session."""
    if page.is_closed():
        raise KeyboardInterrupt("Browser window was closed.")

    current_url = page.url or ""
    parsed_path = urlparse(current_url).path.rstrip("/")

    if not allow_login_url:
        if parsed_path.endswith("/AddDrop") and is_login_screen_visible(page):
            raise SessionExpiredError(f"Redirected to login page ({current_url}).")
        if is_login_screen_visible(page):
            raise SessionExpiredError(f"Login form became visible ({current_url}).")

    try:
        body_text = page.locator("body").inner_text(timeout=1500).lower()
    except Exception:
        return

    expired_markers = (
        "session expired",
        "session has expired",
        "session timed out",
        "session timeout",
        "invalid session",
    )
    if any(marker in body_text for marker in expired_markers):
        raise SessionExpiredError("Detected session expired message on page.")


def wait_for_any(page: Page, locators: list[Locator], timeout_ms: int = 30000, poll_interval: float = 0.25) -> int:
    """Wait until any locator in the list becomes visible and return its index."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        for idx, loc in enumerate(locators):
            try:
                if loc.first.is_visible():
                    return idx
            except Exception:
                pass
        time.sleep(poll_interval)
    raise PlaywrightTimeoutError(f"Timed out after {timeout_ms}ms waiting for expected page state.")


def fill_login_credentials(page: Page, config: Config) -> None:
    """Fill username and password if empty and focus the CAPTCHA input."""
    username_input = page.locator("#username")
    password_input = page.locator("#password")
    captcha_input = page.locator("#captchaString")

    username_input.wait_for(state="visible", timeout=15000)
    if not username_input.input_value().strip():
        username_input.fill(config.portal_user)
    if not password_input.input_value().strip():
        password_input.fill(config.portal_pass)
    if captcha_input.is_visible():
        captcha_input.focus()


def step_1_login_manual(page: Page, config: Config) -> None:
    """Step 1: Open portal, fill credentials, and wait for manual CAPTCHA sign-in."""
    logger.info("Step 1: Navigating to portal %s", config.portal_url)
    page.goto(config.portal_url, wait_until="domcontentloaded")

    fill_login_credentials(page, config)
    logger.info(
        "Step 1: Credentials filled. Please enter the login code in the browser and click 'Sign In'."
    )

    last_info = ""
    check_reg_form = page.locator("#checkRegistration")
    start_btn = page.locator('form#checkRegistration button[type="submit"], button:has-text("Start Registration")')
    verify_input = page.locator("#captchaStringProgInfo")
    top_nav_btn = page.locator('span[onclick*="modifySlots"], :text("View / Modify")')

    while True:
        check_session_expired(page, allow_login_url=True)

        try:
            if check_reg_form.count() > 0:
                logger.info("Step 1: Login succeeded (instructions page loaded).")
                return
        except Exception:
            pass

        for next_loc in (start_btn, verify_input, top_nav_btn):
            try:
                if next_loc.first.is_visible():
                    logger.info("Step 1: Login succeeded.")
                    return
            except Exception:
                pass

        # Re-fill credentials automatically if a failed POST cleared the form
        try:
            username_loc = page.locator("#username")
            if username_loc.is_visible() and not username_loc.input_value().strip():
                logger.info("Step 1: Login form reset; re-filling credentials.")
                fill_login_credentials(page, config)
        except Exception:
            pass

        # Report any validation/auth message shown in #info
        try:
            info_loc = page.locator("#info")
            if info_loc.is_visible():
                info_text = info_loc.inner_text().strip()
                if info_text and info_text != last_info:
                    last_info = info_text
                    logger.warning("Step 1: Portal message (#info): %s — please retry in browser.", info_text)
                    fill_login_credentials(page, config)
        except Exception:
            pass

        time.sleep(0.3)


def step_2_instructions(page: Page) -> None:
    """Step 2: Wait for 'Start Registration' to become visible and click it."""
    start_btn = page.locator('form#checkRegistration button[type="submit"], button:has-text("Start Registration")').first
    next_or_login = page.locator(
        'form#checkRegistration button[type="submit"], button:has-text("Start Registration"), '
        '#captchaStringProgInfo, span[onclick*="modifySlots"], #studLogin, #loginButton'
    ).first

    logger.info("Step 2: Waiting for 'Start Registration' button to appear...")
    next_or_login.wait_for(state="visible", timeout=30000)
    check_session_expired(page)

    if start_btn.is_visible():
        logger.info("Step 2: Clicking 'Start Registration'.")
        start_btn.click()
        return

    logger.info("Step 2: Progressed past instructions page.")


def step_3_verify_manual(page: Page) -> None:
    """Step 3: Wait for manual completion of the second verification code."""
    verify_input = page.locator("#captchaStringProgInfo").first
    top_nav_btn = page.locator('span[onclick*="modifySlots"], :text("View / Modify")').first

    idx = wait_for_any(page, [verify_input, top_nav_btn], timeout_ms=30000)
    if idx == 1:
        logger.info("Step 3: Second verification page skipped; top navigation is already visible.")
        return

    logger.info(
        "Step 3: Second verification page loaded. Please enter the code in the browser and click 'Proceed'."
    )
    try:
        verify_input.focus()
    except Exception:
        pass

    while True:
        check_session_expired(page)
        try:
            if top_nav_btn.is_visible():
                logger.info("Step 3: Verification succeeded.")
                return
        except Exception:
            pass
        time.sleep(0.3)


def click_view_modify(page: Page) -> None:
    """Click 'View / Modify' in the top navigation bar."""
    check_session_expired(page)
    view_modify_btn = page.locator('span[onclick*="modifySlots"], span.btn:has-text("View / Modify")').first
    view_modify_btn.wait_for(state="visible", timeout=20000)
    logger.info("Step 4: Clicking 'View / Modify' in top navigation.")
    view_modify_btn.click()


def click_course_update(page: Page, target_course: str) -> None:
    """Locate TARGET_COURSE in the registered courses table and click its Modify button."""
    check_session_expired(page)
    logger.info("Step 5: Locating course '%s' in registered courses table...", target_course)

    modify_selector = (
        'button:has-text("Modify"), a:has-text("Modify"), '
        'input[type="button"][value*="Modify" i], input[type="submit"][value*="Modify" i], '
        'span.btn:has-text("Modify"), '
        'button:has-text("Update"), a:has-text("Update"), '
        '[onclick*="modify" i], [onclick*="update" i]'
    )
    course_row = (
        page.locator("tr")
        .filter(has_text=re.compile(re.escape(target_course), re.IGNORECASE))
        .filter(has=page.locator(modify_selector))
        .first
    )

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        check_session_expired(page)
        try:
            if course_row.is_visible():
                modify_btn = course_row.locator(modify_selector).first
                logger.info("Step 5: Clicking 'Modify' for course '%s'.", target_course)
                modify_btn.click()
                return
        except Exception:
            pass
        time.sleep(0.25)

    raise PlaywrightTimeoutError(f"Could not find 'Modify' button for course '{target_course}'.")


def wait_for_faculty_table(page: Page) -> None:
    """Wait until the faculty/slot selection table is visible."""
    faculty_table = (
        page.locator("table")
        .filter(has_text="Faculty")
        .filter(has_text="Slot")
        .filter(has_text="Available")
        .first
    )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        check_session_expired(page)
        try:
            if faculty_table.is_visible():
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise PlaywrightTimeoutError("Timed out waiting for faculty/slot selection table.")


def find_matching_rows(page: Page, config: Config) -> list[SeatRow]:
    """Parse the faculty/slot table and return rows matching TARGET_FACULTY, TARGET_SLOT, and optional ROOM_NUMBER."""
    wait_for_faculty_table(page)

    target_slot = normalize_text(config.target_slot)
    target_faculty = normalize_text(config.target_faculty)
    target_room = normalize_text(config.room_number) if config.room_number else ""

    faculty_table = (
        page.locator("table")
        .filter(has_text="Faculty")
        .filter(has_text="Slot")
        .filter(has_text="Available")
        .first
    )
    rows = faculty_table.locator("tbody tr")
    row_count = rows.count()

    matches: list[SeatRow] = []
    for i in range(row_count):
        row = rows.nth(i)
        cells = row.locator("td")
        if cells.count() < 4:
            continue

        slot_text = normalize_text(cells.nth(0).inner_text())
        venue_text = normalize_text(cells.nth(1).inner_text())
        faculty_text = normalize_text(cells.nth(2).inner_text())

        if slot_text != target_slot:
            continue
        if target_faculty not in faculty_text:
            continue
        if target_room and target_room not in venue_text:
            continue

        avail_cell = cells.nth(3)
        span_loc = avail_cell.locator("span").first
        raw_seats = span_loc.inner_text() if span_loc.count() > 0 else avail_cell.inner_text()
        digit_match = re.search(r"\d+", raw_seats)
        seats = int(digit_match.group(0)) if digit_match else 0

        matches.append(
            SeatRow(
                slot=cells.nth(0).inner_text().strip(),
                venue=cells.nth(1).inner_text().strip(),
                faculty=cells.nth(2).inner_text().strip(),
                seats=seats,
                row_locator=row,
            )
        )

    return matches


def click_go_back(page: Page) -> None:
    """Scroll down and click the 'Go Back' button on the faculty/slot selection page."""
    check_session_expired(page)
    go_back_btn = page.locator('button[onclick*="goModifyPage"], button:has-text("Go Back")').first
    go_back_btn.wait_for(state="visible", timeout=15000)
    go_back_btn.scroll_into_view_if_needed()
    logger.info("Polling: Scrolling down and clicking 'Go Back'.")
    go_back_btn.click()


def step_6_poll_and_update(page: Page, config: Config, dry_run: bool) -> None:
    """Step 6: Poll seat availability and either alert (--dry-run) or submit the faculty update."""
    poll_count = 0

    while True:
        poll_count += 1
        check_session_expired(page)
        matches = find_matching_rows(page, config)

        if not matches:
            logger.warning(
                "Poll #%d: No rows matched slot='%s', faculty='%s'%s.",
                poll_count,
                config.target_slot,
                config.target_faculty,
                f", room='{config.room_number}'" if config.room_number else "",
            )
            available_row = None
        else:
            for m in matches:
                logger.info(
                    "Poll #%d: Slot=%s | Venue=%s | Faculty=%s | Available=%d",
                    poll_count,
                    m.slot,
                    m.venue,
                    m.faculty,
                    m.seats,
                )
            available_rows = [m for m in matches if m.seats > 0]
            available_row = max(available_rows, key=lambda r: r.seats) if available_rows else None

        if available_row is not None:
            radio = available_row.row_locator.locator('input[type="radio"][name="courseOption"]').first
            if radio.count() > 0:
                radio.check()
            else:
                logger.warning("Available seats reported (%d), but radio button was not found.", available_row.seats)

            if dry_run:
                print("\a", end="", flush=True)
                logger.info(
                    "[DRY RUN] SEAT AVAILABLE! Slot=%s | Venue=%s | Faculty=%s | Seats=%d",
                    available_row.slot,
                    available_row.venue,
                    available_row.faculty,
                    available_row.seats,
                )
                input("Dry-run pause: inspect the browser window and press Enter to exit...")
                return

            update_btn = page.locator(
                'button[onclick*="UpdateSlots"], button.btn-success:has-text("Update")'
            ).first
            update_btn.wait_for(state="visible", timeout=10000)
            update_btn.scroll_into_view_if_needed()
            logger.info(
                "SEAT AVAILABLE! Submitting update for Slot=%s | Venue=%s | Faculty=%s | Seats=%d",
                available_row.slot,
                available_row.venue,
                available_row.faculty,
                available_row.seats,
            )
            update_btn.click()

            success_msg = page.get_by_text(re.compile(r"Slot Modified Successfully", re.IGNORECASE)).first
            try:
                success_msg.wait_for(state="visible", timeout=10000)
                logger.info("Success confirmed: 'Slot Modified Successfully'.")
                ok_btn = page.locator('button:has-text("OK")').first
                if ok_btn.is_visible():
                    ok_btn.click()
                return
            except PlaywrightTimeoutError:
                logger.warning(
                    "Did not see 'Slot Modified Successfully' modal after clicking Update; "
                    "checking state and continuing poll loop."
                )
                ok_btn = page.locator('button:has-text("OK")').first
                if ok_btn.is_visible():
                    ok_btn.click()

        logger.info("Poll #%d: 0 seats available. Waiting 5s before clicking 'Go Back'...", poll_count)
        time.sleep(5.0)

        click_go_back(page)
        click_course_update(page, config.target_course)


def attach_dialog_handler(page: Page) -> None:
    """Register a dialog handler so JS alerts/confirms are logged and accepted cleanly."""
    def handle_dialog(dialog: Dialog) -> None:
        logger.info("JS %s dialog: %s", dialog.type, dialog.message)
        try:
            dialog.accept()
        except Exception as exc:
            logger.warning("Failed to accept dialog: %s", exc)

    page.on("dialog", handle_dialog)


def launch_browser(p):
    """Launch visible Chromium, falling back to system Chrome or Edge if needed."""
    try:
        return p.chromium.launch(headless=False)
    except Exception as exc:
        logger.warning("Default Playwright Chromium launch failed (%s); trying system Chrome/Edge...", exc)
        for channel in ("chrome", "msedge"):
            try:
                return p.chromium.launch(headless=False, channel=channel)
            except Exception:
                continue
        raise


def run_bot(config: Config, dry_run: bool) -> None:
    """Run the Playwright bot and stop cleanly if the site times out."""
    with sync_playwright() as p:
        browser = launch_browser(p)
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        page = context.new_page()
        attach_dialog_handler(page)

        try:
            try:
                step_1_login_manual(page, config)
                step_2_instructions(page)
                step_3_verify_manual(page)
                click_view_modify(page)
                click_course_update(page, config.target_course)
                step_6_poll_and_update(page, config, dry_run=dry_run)
                if not dry_run:
                    input("Bot finished. Press Enter to close the browser...")
            except SessionExpiredError as exc:
                logger.error("Site timed out / session expired (%s). Stopping script.", exc)
            except PlaywrightTimeoutError as exc:
                logger.error("Site timed out waiting for page/element (%s). Stopping script.", exc)
        finally:
            browser.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FFCS seat-availability monitor and faculty update bot (manual CAPTCHA).")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Alert, beep, and pause when seats > 0 without submitting the final faculty update.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        config = load_config()
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    logger.info(
        "Starting FFCS bot (mode=%s, course=%s, faculty=%s, slot=%s%s)",
        "DRY RUN" if args.dry_run else "LIVE",
        config.target_course,
        config.target_faculty,
        config.target_slot,
        f", room={config.room_number}" if config.room_number else "",
    )

    try:
        run_bot(config, dry_run=args.dry_run)
    except KeyboardInterrupt:
        logger.info("Interrupted by user. Exiting.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
