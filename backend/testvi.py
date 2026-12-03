
import asyncio
from playwright.async_api import async_playwright

async def main():
    print("1. Starting Playwright...", flush=True)

    async with async_playwright() as p:
        print("2. Launching Chromium...", flush=True)

        browser = await p.chromium.launch(headless=False)
        print("3. Chromium launched.", flush=True)

        page = await browser.new_page()

        print("4. Opening Vi website...", flush=True)

        try:
            response = await page.goto(
                "https://www.myvi.in/",
                wait_until="commit",
                timeout=30000
            )
            print("5. Navigation completed.", flush=True)
            print("Status:", response.status if response else "No response", flush=True)

        except Exception as e:
            print("Navigation failed:", repr(e), flush=True)

        await browser.close()
        print("6. Browser closed.", flush=True)

asyncio.run(main())
