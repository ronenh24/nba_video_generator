"""Browser automation for disputing YouTube Content ID claims."""

import re
from contextlib import contextmanager
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


@contextmanager
def studio_session():
    """Keep a dedicated Chrome profile so the user can switch channels between runs."""
    profile = Path.home() / ".nba_video_generator" / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    options = webdriver.ChromeOptions()
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--mute-audio")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(f"--user-data-dir={profile}")
    driver = webdriver.Chrome(options=options)
    try:
        driver.get("https://studio.youtube.com/")
        yield driver
    finally:
        driver.quit()


def enable_ads_and_submit_rating(
    driver: webdriver.Chrome,
    video_id: str,
    timeout_seconds: int,
) -> str:
    wait = WebDriverWait(driver, timeout_seconds)
    driver.get(
        f"https://studio.youtube.com/video/{video_id}/monetization/ads"
    )
    wait.until(
        lambda current: (
            "/monetization/ads" in current.current_url
            and "Watch Page ads & YouTube Premium" in current.page_source
        )
    )

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[@aria-label='Edit video monetization status']")
    )).click()
    on_radio = wait.until(EC.presence_of_element_located(
        (By.XPATH, "//*[@role='radio' and normalize-space(.)='On']")
    ))
    needs_enable = on_radio.get_attribute("aria-checked") != "true"
    if needs_enable:
        on_radio.click()

    next_buttons = driver.find_elements(
        By.XPATH,
        "//button[normalize-space(.)='Next']",
    )
    if not next_buttons and not needs_enable:
        wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//button[normalize-space(.)='Done']")
        )).click()
        return "ads already enabled; existing content rating kept"

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[normalize-space(.)='Next']")
    )).click()
    none_of_above = wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//*[@role='checkbox' and normalize-space(.)='None of the above']")
    ))
    if none_of_above.get_attribute("aria-checked") != "true":
        none_of_above.click()

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[normalize-space(.)='Submit']")
    )).click()
    wait.until(EC.invisibility_of_element_located(
        (By.XPATH, "//*[normalize-space(.)=\"Tell us what's in your video\"]")
    ))

    save_button = wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//main//button[normalize-space(.)='Save']")
    ))
    save_button.click()
    wait.until(lambda current: "All changes saved" in current.page_source)
    return "ads enabled; content rating submitted and settings saved"


def dispute_claim(
    driver: webdriver.Chrome,
    video_id: str,
    full_legal_name: str = "Ronen Huang",
    rationale: str = "my video is protected under fair use",
    timeout_seconds: int = 30,
) -> str:
    """Submit a fair-use dispute for an uploaded YouTube video."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError(f"Invalid YouTube video ID: {video_id}")

    wait = WebDriverWait(driver, timeout_seconds)
    driver.get(f"https://studio.youtube.com/video/{video_id}/claims")
    wait.until(
        lambda current: (
            "/video/" in current.current_url
            and "/claims" in current.current_url
            and "Claim overview" in current.page_source
        )
    )

    take_action_xpath = (
        "//button[.//text()[normalize-space()='Take action']]"
    )
    try:
        take_action = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.XPATH, take_action_xpath))
        )
    except TimeoutException:
        page_text = driver.find_element(By.TAG_NAME, "body").text.casefold()
        if "no claims" in page_text or "no active claims" in page_text:
            return "no claim found"
        raise TimeoutException(
            f"No actionable copyright claim was found for video {video_id}."
        )
    take_action.click()

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[contains(normalize-space(.), 'Dispute')]")
    )).click()
    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[normalize-space(.)='Continue']")
    )).click()

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//*[normalize-space(.)='Copyright exception such as fair use']")
    )).click()
    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[normalize-space(.)='Continue']")
    )).click()

    try:
        wait.until(EC.element_to_be_clickable(
                (By.XPATH, "//button[normalize-space(.)='Continue']")
        )).click()
    except Exception:
        pass

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//*[contains(normalize-space(.), 'I believe my video is protected under fair use')]")
    )).click()
    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[normalize-space(.)='Continue']")
    )).click()

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[contains(normalize-space(.), 'Type of reuse')]")
    )).click()
    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//*[@role='option' and normalize-space(.)='Other']")
    )).click()

    rationale_field = wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//textarea")
    ))
    rationale_field.clear()
    rationale_field.send_keys(rationale)

    checkboxes = wait.until(
        lambda current: current.find_elements(
            By.XPATH,
            "//*[@role='checkbox']",
        )
    )
    if len(checkboxes) != 3:
        raise NoSuchElementException(
            f"Expected 3 dispute agreement checkboxes; found {len(checkboxes)}"
        )
    for checkbox in checkboxes:
        if checkbox.get_attribute("aria-checked") != "true":
            checkbox.click()

    signature = wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//input[@aria-label='Signature'] | //textarea[@aria-label='Signature']")
    ))
    signature.clear()
    signature.send_keys(full_legal_name)

    wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//button[normalize-space(.)='Submit']")
    )).click()
    wait.until(EC.presence_of_element_located(
        (By.XPATH, "//*[normalize-space(.)='Dispute submitted']")
    ))
    close_buttons = driver.find_elements(
        By.XPATH,
        "//button[normalize-space(.)='Close']",
    )
    if close_buttons:
        close_buttons[-1].click()
    wait.until(EC.invisibility_of_element_located(
        (By.XPATH, "//*[normalize-space(.)='Dispute submitted']")
    ))

    return "dispute submitted"
