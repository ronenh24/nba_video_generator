"""Browser automation for disputing YouTube Content ID claims."""

import re
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from selenium import webdriver
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


_VIDEO_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{11}")
_CONTINUE_XPATH = "//button[normalize-space(.)='Continue']"
_CHECKBOX_XPATH = "//*[@role='checkbox']"
_AGREEMENT_LABELS = (
    "My video does not infringe the claimed copyright",
    "I understand that the claimant will be able to review my video",
    "I understand that filing fraudulent disputes may result in termination",
)
_COLLABORATOR_HANDLE = "@NBAFullPlayHighlights"
_COLLABORATOR_LINK_PATTERN = re.compile(
    r"https://studio\.youtube\.com/channel/([A-Za-z0-9_-]+)/collaboration/"
    r"([A-Za-z0-9_-]+)(?:\?[^\s\"<>]*)?"
)


@contextmanager
def studio_session():
    """Keep a dedicated Chrome profile so the user can switch channels between runs."""
    profile = Path.home() / ".nba_video_generator" / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    options = webdriver.ChromeOptions()
    options.add_argument("--start-maximized")
    options.add_argument("--mute-audio")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(f"--user-data-dir={profile}")
    driver = webdriver.Chrome(options=options)
    try:
        driver.get("https://studio.youtube.com/")
        yield driver
    finally:
        driver.quit()


def _visible_elements(driver, xpath: str):
    return [
        element
        for element in driver.find_elements(By.XPATH, xpath)
        if element.is_displayed()
    ]


def _invite_link_for_video(
    driver: webdriver.Chrome,
    video_id: str,
    timeout_seconds: int,
) -> dict[str, str]:
    wait = WebDriverWait(driver, timeout_seconds)
    driver.get(f"https://studio.youtube.com/video/{video_id}/edit")
    wait.until(
        lambda current: (
            f"/video/{video_id}/edit" in current.current_url
            and "Video details" in current.page_source
        )
    )

    invite_xpath = "//button[normalize-space(.)='Invite a collaborator']"
    if not _visible_elements(driver, invite_xpath):
        wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, "//button[normalize-space(.)='Show more']")
            )
        ).click()
    wait.until(EC.element_to_be_clickable((By.XPATH, invite_xpath))).click()

    search = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//input[@aria-label='Search for a channel']")
        )
    )
    search.clear()
    search.send_keys(_COLLABORATOR_HANDLE.lstrip("@"))

    def matching_channel_option(current):
        options = _visible_elements(current, "//*[@role='option']")
        return next(
            (
                option
                for option in options
                if _COLLABORATOR_HANDLE.casefold() in option.text.casefold()
            ),
            False,
        )

    wait.until(matching_channel_option).click()
    create_link = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//button[normalize-space(.)='Create link']")
        )
    )
    create_link.click()

    def invite_url_visible(current):
        match = _COLLABORATOR_LINK_PATTERN.search(
            current.find_element(By.TAG_NAME, "body").text
        )
        return match

    match = wait.until(invite_url_visible)
    invite_url = match.group(0)
    recipient_channel_id = match.group(1)

    copy_buttons = _visible_elements(
        driver,
        "//ytcp-video-collaborator-invite-link-dialog//"
        "ytcp-icon-button[@id='copy-button']",
    )
    if not copy_buttons:
        raise TimeoutException("The generated collaborator link could not be copied.")
    driver.execute_script("arguments[0].click()", copy_buttons[-1])

    close_buttons = _visible_elements(
        driver,
        "//ytcp-video-collaborator-invite-link-dialog//"
        "ytcp-icon-button[@id='close-button']",
    )
    if not close_buttons:
        raise TimeoutException("The collaborator link dialog could not be closed.")
    driver.execute_script("arguments[0].click()", close_buttons[-1])
    wait.until(
        EC.invisibility_of_element_located(
            (By.CSS_SELECTOR, "ytcp-video-collaborator-invite-link-dialog")
        )
    )

    save_button = wait.until(
        lambda current: next(
            (
                button
                for button in _visible_elements(
                    current,
                    "//button[normalize-space(.)='Save']",
                )
                if button.is_enabled()
            ),
            False,
        )
    )
    save_button.click()
    wait.until(EC.invisibility_of_element(save_button))
    wait.until(
        lambda current: bool(
            _visible_elements(
                current,
                "//button[normalize-space(.)='Manage collaborators']",
            )
        )
    )
    return {
        "video_id": video_id,
        "invite_url": invite_url,
        "recipient_channel_id": recipient_channel_id,
    }


def _accept_collaborator_invite(
    driver: webdriver.Chrome,
    invite: dict[str, str],
    timeout_seconds: int,
) -> None:
    wait = WebDriverWait(driver, timeout_seconds)
    invite_url = urlsplit(invite["invite_url"])
    query = [
        (key, value)
        for key, value in parse_qsl(invite_url.query, keep_blank_values=True)
        if key != "v"
    ]
    query.append(("v", invite["video_id"]))
    driver.get(urlunsplit(invite_url._replace(query=urlencode(query))))

    def invite_for_expected_video(current):
        if (
            f"/channel/{invite['recipient_channel_id']}/" not in current.current_url
            or f"v={quote(invite['video_id'])}" not in current.current_url
        ):
            return False
        return "invited to collaborate" in current.find_element(
            By.TAG_NAME, "body"
        ).text.casefold()

    wait.until(invite_for_expected_video)
    accept_button = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//button[normalize-space(.)='Accept']")
        )
    )
    accept_button.click()
    invite_dialog_closed = EC.invisibility_of_element_located(
        (By.CSS_SELECTOR, "ytcp-collaboration-acceptance-dialog")
    )
    while not invite_dialog_closed(driver):
        time.sleep(0.5)


def invite_collaborators(
    driver: webdriver.Chrome,
    video_ids: list[str],
    timeout_seconds: int = 30,
) -> list[dict[str, str]]:
    """Create collaborator invites, switch to the recipient channel, and accept."""
    if not video_ids:
        raise ValueError("Provide at least one YouTube video ID.")
    if len(set(video_ids)) != len(video_ids):
        raise ValueError("A YouTube video ID can only be processed once.")
    for video_id in video_ids:
        if not _VIDEO_ID_PATTERN.fullmatch(video_id):
            raise ValueError(f"Invalid YouTube video ID: {video_id}")

    invites = []
    failures = []
    for video_id in video_ids:
        try:
            invite = _invite_link_for_video(driver, video_id, timeout_seconds)
            invites.append(invite)
            print(
                f"Created collaborator invite for {video_id}: "
                f"{invite['invite_url']}"
            )
        except Exception as exc:
            failures.append(f"{video_id}: {exc}")
            print(f"Could not create collaborator invite for {video_id}: {exc}")
            traceback.print_exc()

    if not invites:
        raise RuntimeError(
            "Could not create any collaborator invites. " + "; ".join(failures)
        )
    if failures:
        raise RuntimeError(
            "Not all collaborator invites were created; staying on the owner "
            "channel. " + "; ".join(failures)
        )

    recipient_channel_ids = {invite["recipient_channel_id"] for invite in invites}
    if len(recipient_channel_ids) != 1:
        raise RuntimeError(
            "Collaborator invites point to different recipient channels; "
            "staying on the owner channel."
        )
    recipient_channel_id = recipient_channel_ids.pop()
    print(f"Created and saved {len(invites)} invite link(s).")
    driver.get(f"https://studio.youtube.com/channel/{recipient_channel_id}")
    WebDriverWait(driver, timeout_seconds).until(
        lambda current: (
            f"/channel/{recipient_channel_id}" in current.current_url
            and "Channel dashboard"
            in current.find_element(By.TAG_NAME, "body").text
        )
    )
    print(f"Switched Studio to recipient channel {recipient_channel_id}.")

    # The copied URL is shared by the channel pair; v selects the matching invite.
    for invite in invites:
        try:
            _accept_collaborator_invite(driver, invite, timeout_seconds)
            print(f"Accepted collaborator invite for {invite['video_id']}.")
        except Exception as exc:
            failures.append(f"{invite['video_id']}: {exc}")
            print(
                f"Could not accept collaborator invite for "
                f"{invite['video_id']}: {exc}"
            )
    if failures:
        raise RuntimeError(
            f"Collaborator invite processing failed for {len(failures)} video(s): "
            + "; ".join(failures)
        )
    return invites


def _ensure_checkbox_checked(wait, checkbox, label_text: str) -> None:
    if checkbox.get_attribute("aria-checked") == "true":
        return
    label = wait.until(
        EC.element_to_be_clickable(
            (
                By.XPATH,
                f"//*[text()[contains(normalize-space(.), '{label_text}')]]",
            )
        )
    )
    label.click()
    wait.until(lambda _driver: checkbox.get_attribute("aria-checked") == "true")


def _visible_checkboxes(driver):
    return [
        checkbox
        for checkbox in driver.find_elements(By.XPATH, _CHECKBOX_XPATH)
        if checkbox.is_displayed()
    ]


def _agreement_checkboxes_ready(driver):
    checkboxes = _visible_checkboxes(driver)
    return checkboxes if len(checkboxes) >= 3 else False


def _button_xpath(label: str) -> str:
    return (
        f"(//button[normalize-space(.)='{label}'] | "
        f"//*[@role='button' and normalize-space(.)='{label}'])"
    )


def _visible_enabled_button(driver, label: str):
    return next(
        (
            button
            for button in driver.find_elements(By.XPATH, _button_xpath(label))
            if button.is_displayed() and button.is_enabled()
        ),
        False,
    )


def _next_or_done_action(driver):
    next_button = _visible_enabled_button(driver, "Next")
    if next_button:
        return "Next", next_button
    done_button = _visible_enabled_button(driver, "Done")
    if done_button:
        return "Done", done_button
    return False


def enable_ads_and_submit_rating(
    driver: webdriver.Chrome,
    video_id: str,
    timeout_seconds: int,
) -> str:
    """Enable watch-page ads and save the monetization setting in Studio."""
    if not _VIDEO_ID_PATTERN.fullmatch(video_id):
        raise ValueError(f"Invalid YouTube video ID: {video_id}")

    wait = WebDriverWait(driver, timeout_seconds)
    driver.get(f"https://studio.youtube.com/video/{video_id}/monetization/ads")
    edit_button_xpath = (
        "//*[@role='button' and @aria-label='Edit video monetization status']"
    )

    def monetization_page_ready(current):
        if "/monetization/ads" not in current.current_url:
            return False
        visible_edit_buttons = [
            button
            for button in current.find_elements(By.XPATH, edit_button_xpath)
            if button.is_displayed()
        ]
        page_text = current.find_element(By.TAG_NAME, "body").text.casefold()
        return visible_edit_buttons or "ineligible" in page_text

    wait.until(monetization_page_ready)
    edit_buttons = [
        button
        for button in driver.find_elements(By.XPATH, edit_button_xpath)
        if button.is_displayed()
    ]
    page_text = driver.find_element(By.TAG_NAME, "body").text.casefold()
    if not edit_buttons:
        if "ineligible" in page_text:
            return "ads unavailable; YouTube marks this video ineligible"
        raise TimeoutException(
            "The video monetization settings are not currently available."
        )

    edit_button = edit_buttons[0]
    if not edit_button.is_enabled():
        if "ineligible" in page_text:
            return "ads unavailable; YouTube marks this video ineligible"
        raise TimeoutException(
            "The video monetization settings are not currently editable."
        )

    edit_button.click()
    on_radio = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//*[@role='radio' and normalize-space(.)='On']")
        )
    )
    needs_enable = on_radio.get_attribute("aria-checked") != "true"
    if needs_enable:
        on_radio.click()
        wait.until(lambda _driver: on_radio.get_attribute("aria-checked") == "true")

    next_or_done = wait.until(_next_or_done_action)
    action, action_button = next_or_done
    if action == "Done":
        action_button.click()
        if not needs_enable:
            return "ads already enabled; no changes made"
    else:
        action_button.click()
        wait.until(
            lambda current: "Tell us what" in current.find_element(
                By.TAG_NAME, "body"
            ).text
        )
        none_of_above = wait.until(
            EC.presence_of_element_located(
                (
                    By.XPATH,
                    "//*[@role='checkbox' and contains(@aria-label, "
                    "'None of the above')]",
                )
            )
        )
        _ensure_checkbox_checked(wait, none_of_above, "None of the above")
        wait.until(
            EC.element_to_be_clickable((By.XPATH, _button_xpath("Submit")))
        ).click()
        wait.until(
            lambda current: "Tell us what" not in current.find_element(
                By.TAG_NAME, "body"
            ).text
        )

    wait.until(
        EC.element_to_be_clickable((By.XPATH, _button_xpath("Save")))
    ).click()
    wait.until(lambda current: "All changes saved" in current.page_source)
    return "ads enabled and monetization settings saved"


def dispute_claim(
    driver: webdriver.Chrome,
    video_id: str,
    full_legal_name: str = "Ronen Huang",
    rationale: str = "does not infringe the claimed copyright",
    timeout_seconds: int = 30,
) -> str:
    """Submit a fair-use dispute for an uploaded YouTube video."""
    if not _VIDEO_ID_PATTERN.fullmatch(video_id):
        raise ValueError(f"Invalid YouTube video ID: {video_id}")
    if not full_legal_name.strip():
        raise ValueError("A legal name is required to submit a dispute.")
    if not rationale.strip():
        raise ValueError("A fair-use rationale is required to submit a dispute.")

    wait = WebDriverWait(driver, timeout_seconds)
    driver.get(f"https://studio.youtube.com/video/{video_id}/claims")
    wait.until(
        lambda current: (
            f"/video/{video_id}/claims" in current.current_url
            and "Claim overview" in current.page_source
        )
    )

    try:
        take_action = WebDriverWait(driver, timeout_seconds).until(
            EC.element_to_be_clickable(
                (
                    By.XPATH,
                    "//button[.//text()[normalize-space()='Take action']]",
                )
            )
        )
    except TimeoutException:
        page_text = driver.find_element(By.TAG_NAME, "body").text.casefold()
        if "dispute under review" in page_text:
            return "dispute already submitted; under review"
        if "no claims" in page_text or "no active claims" in page_text:
            return "no claim found"
        raise TimeoutException(
            f"No actionable copyright claim was found for video {video_id}."
        )

    take_action.click()
    wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//button[contains(normalize-space(.), 'Dispute')]")
        )
    ).click()
    wait.until(EC.element_to_be_clickable((By.XPATH, _CONTINUE_XPATH))).click()

    wait.until(
        EC.presence_of_element_located(
            (By.XPATH, "//*[contains(normalize-space(.), 'Dispute claim:')]")
        )
    )
    wait.until(EC.element_to_be_clickable((By.XPATH, _CONTINUE_XPATH))).click()

    wait.until(
        EC.element_to_be_clickable(
            (
                By.XPATH,
                "//*[@role='radio' and contains(normalize-space(.), "
                "'Copyright exception such as fair use')]",
            )
        )
    ).click()
    wait.until(EC.element_to_be_clickable((By.XPATH, _CONTINUE_XPATH))).click()

    affirmation = wait.until(
        EC.presence_of_element_located(
            (
                By.XPATH,
                "//*[@role='checkbox' and contains(@aria-label, "
                "'I believe my video is protected under fair use')]",
            )
        )
    )
    _ensure_checkbox_checked(
        wait,
        affirmation,
        "I believe my video is protected under fair use",
    )
    wait.until(EC.element_to_be_clickable((By.XPATH, _CONTINUE_XPATH))).click()

    wait.until(
        EC.element_to_be_clickable(
            (
                By.XPATH,
                "//*[@role='button' and contains(normalize-space(.), "
                "'Type of reuse')]",
            )
        )
    ).click()
    wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//*[@role='option' and normalize-space(.)='Other']")
        )
    ).click()

    rationale_field = wait.until(
        EC.element_to_be_clickable((By.XPATH, "//textarea"))
    )
    rationale_field.clear()
    rationale_field.send_keys(rationale)

    agreement_checkboxes = wait.until(_agreement_checkboxes_ready)
    if len(agreement_checkboxes) != 3:
        raise NoSuchElementException(
            "Expected exactly 3 dispute agreement checkboxes; "
            f"found {len(agreement_checkboxes)}."
        )
    for checkbox, label_text in zip(agreement_checkboxes, _AGREEMENT_LABELS):
        _ensure_checkbox_checked(wait, checkbox, label_text)

    signature = wait.until(
        EC.element_to_be_clickable(
            (
                By.XPATH,
                "//input[@aria-label='Signature'] | "
                "//textarea[@aria-label='Signature']",
            )
        )
    )
    signature.clear()
    signature.send_keys(full_legal_name)

    wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//button[normalize-space(.)='Submit']")
        )
    ).click()
    wait.until(
        EC.presence_of_element_located(
            (By.XPATH, "//*[normalize-space(.)='Dispute submitted']")
        )
    )

    close_buttons = driver.find_elements(
        By.XPATH, "//button[normalize-space(.)='Close']"
    )
    if close_buttons:
        close_buttons[-1].click()
    wait.until(
        EC.invisibility_of_element_located(
            (By.XPATH, "//*[normalize-space(.)='Dispute submitted']")
        )
    )
    return "dispute submitted"
