"""Browser automation for disputing YouTube Content ID claims."""

import re
from contextlib import contextmanager
from pathlib import Path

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
