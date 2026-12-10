"""Editable AnyKeys script. JSON lines on stdin and stdout."""

import asyncio
import json
import re
import sys
from urllib.parse import urlsplit

from playwright.async_api import Error, async_playwright


CHATGPT_URL = "https://chatgpt.com/"


def report(state, message):
    print(json.dumps({"state": state, "message": message}), flush=True)


async def fill_composer(page, composer, text):
    if "\n" not in text or not await composer.evaluate("element => element.isContentEditable"):
        await composer.fill(text)
        return
    # Shift+Enter creates a line break in the rich-text composer without sending.
    first, *rest = text.replace("\r\n", "\n").split("\n")
    await composer.fill(first)
    for line in rest:
        await composer.press("Shift+Enter")
        if line:
            await page.keyboard.insert_text(line)


async def send(page, text):
    clicked = False
    try:
        await page.goto(CHATGPT_URL, wait_until="domcontentloaded")
        if urlsplit(page.url).netloc != "chatgpt.com":
            return "Войдите в ChatGPT в окне Firefox и повторите отправку."
        composer = page.locator("#prompt-textarea, #mobile-composer-prompt").filter(visible=True).first
        login = page.get_by_test_id("login-button").or_(
            page.get_by_role("button", name=re.compile(r"^(Log in|Sign in|Войти)$"))
        ).filter(visible=True).first
        await composer.or_(login).first.wait_for()
        if await login.is_visible():
            return "Войдите в ChatGPT в окне Firefox и повторите отправку."

        messages = page.locator('[data-message-author-role="user"]')
        if urlsplit(page.url).path != "/" or await messages.count():
            return "ChatGPT не открыл новый чат."

        await fill_composer(page, composer, text)
        send_button = page.get_by_test_id("send-button").or_(
            page.get_by_role("button", name=re.compile(r"^(Send message|Send prompt|Отправить сообщение)$"))
        ).or_(composer.locator("xpath=ancestor::form[1]").locator('button[type="submit"]'))
        clicked = True
        await send_button.filter(visible=True).first.click()
        await page.wait_for_function(
            """() => location.origin === 'https://chatgpt.com' &&
                (location.pathname.startsWith('/c/') ||
                 document.querySelector('[data-message-author-role="user"]'))"""
        )
    except Error:
        if clicked:
            return "ChatGPT не подтвердил отправку. Проверьте чат в Firefox."
        return "Не удалось открыть поле ввода ChatGPT. Проверьте вкладку Firefox."
    return None


async def read_request(reader):
    # AnyKeys sends one request at a time, and waits for its status before the next.
    chunks = []
    while chunk := await reader.read(65536):
        chunks.append(chunk)
        if chunk.endswith(b"\n"):
            return json.loads(b"".join(chunks))
    return None


async def main():
    reader = asyncio.StreamReader()
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader, loop=loop),
        sys.stdin.buffer,
    )
    async with async_playwright() as playwright:
        context = await playwright.firefox.launch_persistent_context(
            sys.argv[1], headless=False, locale="en-US"
        )
        context.set_default_timeout(12000)
        context.set_default_navigation_timeout(18000)
        page = context.pages[0] if context.pages else await context.new_page()
        closed = asyncio.Event()
        context.on("close", lambda *_: closed.set())
        page.on("close", lambda *_: closed.set())
        try:
            await page.goto(CHATGPT_URL, wait_until="domcontentloaded")
            report("ready", "Firefox открыт. При необходимости войдите в ChatGPT.")
            while not closed.is_set():
                request = asyncio.create_task(read_request(reader))
                closing = asyncio.create_task(closed.wait())
                done, pending = await asyncio.wait(
                    (request, closing), return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                if closing in done:
                    return
                message = request.result()
                if message is None:
                    return
                error = await send(page, message["text"])
                report("error" if error else "sent", error or "Запрос отправлен.")
        finally:
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
