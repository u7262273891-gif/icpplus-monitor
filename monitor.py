"""
ICPPLUS appointment monitor.
Checks the configured profiles once per run and sends Telegram alerts
when the appointment calendar appears. It does not solve CAPTCHA or book appointments.
"""
import json
import os
import random
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException

BASE_URL = "https://sede.administracionespublicas.gob.es/icpplus/index.html"
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
PROFILES_FILE = os.path.join(DATA_DIR, "profiles.json")
STATUS_FILE = os.path.join(DATA_DIR, "status.json")

DEFAULT_SELECTORS = {
    "cookie_accept_xpath": "//button[contains(text(),'Aceptar')]",
    "province_select_id": "form",
    "province_submit_id": "btnAceptar",
    "no_cert_link_xpath": "//a[contains(text(),'sin certificado')]",
    "tramite_select_id": "tramiteGrupo[0]",
    "tramite_submit_id": "btnEntrar",
    "intermediate_continue_xpaths": ["//input[@id='btnEntrar']"],
    "calendar_indicator_id": "calendario",
}
DEFAULT_NO_SLOTS_PHRASES = [
    "no hay citas disponibles",
    "no existen citas disponibles",
    "en este momento no hay citas disponibles",
    "no hay horas disponibles",
]

def human_delay(a=0.4, b=1.0):
    time.sleep(random.uniform(a, b))

def build_driver():
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1280,900")
    options.add_argument("--lang=es-ES")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(60)
    return driver

def wait_and_click(driver, by, value, timeout=20):
    elem = WebDriverWait(driver, timeout).until(
        EC.element_to_be_clickable((by, value))
    )
    elem.click()
    return elem

def wait_for(driver, by, value, timeout=20):
    return WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((by, value))
    )

def check_appointments(driver, profile, log):
    sel = {**DEFAULT_SELECTORS, **(profile.get("selectors") or {})}
    no_slots_phrases = profile.get("no_slots_phrases") or DEFAULT_NO_SLOTS_PHRASES

    log("Opening ICPPLUS home page...")
    driver.get(BASE_URL)
    human_delay(2, 4)
    try:
        wait_and_click(driver, By.XPATH, sel["cookie_accept_xpath"], timeout=5)
        human_delay()
    except TimeoutException:
        pass

    log(f"Selecting province '{profile['province']}'...")
    province_select = Select(wait_for(driver, By.ID, sel["province_select_id"]))
    province_select.select_by_visible_text(profile["province"])
    human_delay()
    wait_and_click(driver, By.ID, sel["province_submit_id"])
    human_delay(2, 4)

    log("Choosing 'sin certificado digital'...")
    wait_and_click(driver, By.XPATH, sel["no_cert_link_xpath"])
    human_delay(2, 4)

    log(f"Selecting procedure '{profile['procedure_name']}'...")
    tramite_select = Select(wait_for(driver, By.ID, sel["tramite_select_id"]))
    tramite_select.select_by_visible_text(profile["procedure_name"])
    human_delay()
    wait_and_click(driver, By.ID, sel["tramite_submit_id"])
    human_delay(2, 4)

    for xpath in sel.get("intermediate_continue_xpaths", []):
        try:
            wait_and_click(driver, By.XPATH, xpath, timeout=8)
            human_delay(1, 2)
        except TimeoutException:
            continue

    page_text = driver.page_source.lower()
    for phrase in no_slots_phrases:
        if phrase.lower() in page_text:
            log(f"No-slots message found ('{phrase}').")
            return False, driver.current_url

    try:
        wait_for(driver, By.ID, sel["calendar_indicator_id"], timeout=8)
        log("Calendar element found - appointments may be available.")
        return True, driver.current_url
    except TimeoutException:
        log("No calendar element found - assuming no slots.")
        return False, driver.current_url

def send_telegram(subject, body):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram secrets are missing; notification skipped.")
        return

    text = f"{subject}\n\n{body}"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
    }).encode("utf-8")
    request = urllib.request.Request(url, data=data)

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print("Telegram notification sent:", response.status)
    except Exception as exc:
        print(f"Telegram send error: {exc}")

def load_profiles():
    with open(PROFILES_FILE, "r", encoding="utf-8") as file:
        return json.load(file)

def load_status():
    if not os.path.exists(STATUS_FILE):
        return {"profiles": {}, "last_run": None}
    with open(STATUS_FILE, "r", encoding="utf-8") as file:
        return json.load(file)

def save_status(status):
    with open(STATUS_FILE, "w", encoding="utf-8") as file:
        json.dump(status, file, indent=2, ensure_ascii=False)

def run_profile(profile):
    logs = []

    def log(message):
        timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        line = f"[{timestamp}] {message}"
        logs.append(line)
        print(f"[{profile['name']}] {line}")

    driver = None
    try:
        driver = build_driver()
        available, url = check_appointments(driver, profile, log)
        return {
            "name": profile["name"],
            "province": profile["province"],
            "procedure_name": profile["procedure_name"],
            "status": "available" if available else "unavailable",
            "url": url,
            "last_check": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "logs": logs[-15:],
        }
    except (WebDriverException, Exception) as exc:
        log(f"Monitor error: {exc}")
        return {
            "name": profile["name"],
            "province": profile["province"],
            "procedure_name": profile["procedure_name"],
            "status": "error",
            "url": None,
            "last_check": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "logs": logs[-15:],
        }
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass

def main():
    profiles = load_profiles()
    status = load_status()
    status.setdefault("profiles", {})

    if not profiles:
        print("No profiles configured in data/profiles.json.")
        status["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_status(status)
        return

    for profile in profiles:
        if not profile.get("enabled", True):
            print(f"Skipping disabled profile: {profile['name']}")
            continue

        print(f"=== Checking profile: {profile['name']} ===")
        result = run_profile(profile)
        status["profiles"][profile["id"]] = result

        if result["status"] == "available":
            subject = f"🔔 ICPPLUS: possible huellas appointment - {result['name']}"
            body = (
                "POSSIBLE APPOINTMENT AVAILABILITY\n\n"
                f"Province: {result['province']}\n"
                f"Procedure: {result['procedure_name']}\n"
                f"Link: {result['url']}\n\n"
                "This is an automatic indication, not a confirmed appointment. "
                "Open the official link, verify availability, and complete "
                "CAPTCHA/SMS and booking manually."
            )
            send_telegram(subject, body)

        human_delay(1.5, 3)

    status["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_status(status)
    print("Monitor run finished.")

if __name__ == "__main__":
    main()
