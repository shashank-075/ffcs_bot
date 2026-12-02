import os
import time
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, Page, TimeoutError as PlaywrightTimeoutError

# Load environment variables
load_dotenv()

PORTAL_URL = os.getenv("PORTAL_URL")
PORTAL_USER = os.getenv("PORTAL_USER")
PORTAL_PASS = os.getenv("PORTAL_PASS")
TARGET_COURSE = os.getenv("TARGET_COURSE")
TARGET_FACULTY = os.getenv("TARGET_FACULTY")
TARGET_SLOT = os.getenv("TARGET_SLOT")
ROOM_NUMBER = os.getenv("ROOM_NUMBER")

def manual_login(page: Page):
    """Fills credentials and waits for YOU to solve the captchas."""
    print("\n" + "="*50)
    print("[ACTION REQUIRED]")
    print("1. I have filled your username and password.")
    print("2. Please type the CAPTCHA in the browser and click 'Sign In'.")
    print("3. Wait for the page to load, then click 'Start Registration'.")
    print("4. Type the second CAPTCHA and click 'Proceed'.")
    print("="*50)
    
    page.goto(PORTAL_URL, wait_until="domcontentloaded")
    page.locator("#username").fill(PORTAL_USER)
    page.locator("#password").fill(PORTAL_PASS)
    
    # Wait indefinitely (up to 5 minutes) for you to finish the login
    try:
        page.wait_for_selector("span:has-text('View / Modify')", timeout=300000)
        print("[+] Dashboard loaded! Taking over now...")
    except PlaywrightTimeoutError:
        print("[-] Timed out waiting for you to log in (5 mins). Exiting.")
        raise Exception("Manual login timeout")

def poll_for_slot(page: Page):
    """The core loop: Navigate to Modify, check slots, and safely refresh."""
    print("[INFO] Starting polling loop...")
    
    while True:
        # 1. Check if we got kicked out
        if "Your session has expired!" in page.content():
            print("[!] Session Expired! Restarting bot...")
            return False 

        try:
            # 2. Ensure we are on the View/Modify page
            view_modify_btn = page.locator("span:has-text('View / Modify')")
            if view_modify_btn.count() > 0 and view_modify_btn.is_visible():
                view_modify_btn.click()
                page.wait_for_timeout(1000)
            
            # 3. Find target course and click Modify
            target_row = page.locator("tr", has_text=TARGET_COURSE)
            if target_row.count() == 0:
                print("[-] Could not find course in table. Clicking View/Modify to refresh...")
                continue
                
            target_row.locator("button:has-text('Modify')").click()
            page.wait_for_timeout(1000) # Let the slot table load
            
            # 4. Search for the exact Slot + Faculty + Room
            # (We use filter to ensure all conditions match on the same row)
            slot_row = page.locator("tr") \
                .filter(has_text=TARGET_SLOT) \
                .filter(has_text=TARGET_FACULTY) \
                .filter(has_text=ROOM_NUMBER)
            
            if slot_row.count() > 0:
                radio_btn = slot_row.locator("input[type='radio']")
                
                # If radio button exists, seats are > 0
                if radio_btn.count() > 0:
                    seats_span = slot_row.locator("span").inner_text()
                    print(f"[!] Found {TARGET_SLOT} / {ROOM_NUMBER} with {seats_span} seats!")
                    
                    if int(seats_span) > 0:
                        print("[🎉] Seat available! Selecting and updating...")
                        radio_btn.check()
                        page.wait_for_timeout(500)
                        
                        page.locator("button:has-text('Update')").scroll_into_view_if_needed()
                        page.locator("button:has-text('Update')").click()
                        
                        page.wait_for_selector("text=Slot Modified Successfully", timeout=10000)
                        print("[🎉] SUCCESS! Slot Modified Successfully.")
                        page.locator("button:has-text('OK')").click()
                        return True # Success, exit loop
                else:
                    print(f"[-] Found slot/faculty/room, but 0 seats.")
            else:
                print(f"[-] {TARGET_SLOT} / {TARGET_FACULTY} / {ROOM_NUMBER} not found yet. Waiting...")
                
            # 5. SAFE REFRESH: Instead of reloading the page, click "Go Back"
            go_back_btn = page.locator("button:has-text('Go Back')")
            if go_back_btn.count() > 0:
                go_back_btn.click()
            else:
                # Fallback if 'Go Back' isn't there
                page.locator("span:has-text('View / Modify')").click()
                
            page.wait_for_timeout(5000) # Wait 5 seconds before checking again
            
        except Exception as e:
            print(f"[-] Error in loop: {e}. Trying to recover...")
            # Attempt to click "Home" to reset state if stuck
            try:
                page.locator("span:has-text('Home')").click()
                page.wait_for_timeout(2000)
            except:
                pass


def main():
    with sync_playwright() as p:
        print("\n[INFO] Starting Manual Login / Loop Tester...")
        browser = p.chromium.launch(headless=False, slow_mo=100) 
        context = browser.new_context()
        page = context.new_page()
        
        while True:
            try:
                manual_login(page)
                success = poll_for_slot(page)
                
                if success:
                    print("\n[+] Bot has finished its task. Keeping browser open for 30 seconds.")
                    page.wait_for_timeout(30000)
                    break
                    
            except Exception as e:
                print(f"\n[!] Error: {e}")
                print("Restarting in 5 seconds...")
                page.wait_for_timeout(5000)
                page.goto(PORTAL_URL)
        browser.close()

if __name__ == "__main__":
    main()