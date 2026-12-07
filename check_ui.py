from playwright.sync_api import sync_playwright
from pathlib import Path
import time
out=Path(__file__).parent
with sync_playwright() as pw:
 browser=pw.chromium.launch(headless=True, executable_path='/usr/bin/chromium', args=['--no-sandbox'])
 page=browser.new_page(viewport={'width':1440,'height':1040},device_scale_factor=1)
 errors=[]
 page.on('pageerror',lambda e:errors.append(str(e)))
 page.goto('file:///mnt/data/MobiLink_Visual_Simulator/index.html',wait_until='networkidle',timeout=60000)
 page.screenshot(path=str(out/'preview_desktop.png'),full_page=True)
 print('MODE:', page.locator('#backend').inner_text(),'STEP',page.locator('#stepLabel').inner_text())
 page.locator('#next').click()
 page.wait_for_timeout(150)
 print('1',page.locator('#storyTitle').inner_text())
 page.locator('#next').click()
 page.wait_for_timeout(180)
 print('2',page.locator('#storyTitle').inner_text(), 'RESULT',page.locator('#resultArrival').inner_text())
 page.screenshot(path=str(out/'preview_scenario.png'),full_page=True)
 page.locator('#play').click()
 page.wait_for_timeout(5200)
 print('FINAL',page.locator('#storyTitle').inner_text(),page.locator('#resultArrival').inner_text())
 page.screenshot(path=str(out/'preview_final.png'),full_page=True)
 print('ERRORS',errors)
 m=browser.new_page(viewport={'width':390,'height':844},device_scale_factor=1)
 m.goto('file:///mnt/data/MobiLink_Visual_Simulator/index.html',wait_until='networkidle',timeout=60000)
 m.screenshot(path=str(out/'preview_mobile.png'),full_page=True)
 print('MOBILE_MODE',m.locator('#backend').inner_text(),'SCROLL_WIDTH',m.evaluate('document.documentElement.scrollWidth'),'SCREEN',m.evaluate('window.innerWidth'))
 print('MOBILE_ERRORS', errors)
 browser.close()
