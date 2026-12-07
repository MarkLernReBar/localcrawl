"""Browser interaction module — Playwright-based page interaction."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..config import get_settings
from ..utils.html_to_md import html_to_markdown
from .url_safety import SSRFBlockedError, validate_url


@dataclass
class BrowserSession:
    """A browser interaction session."""

    id: str
    url: str
    created_at: float = field(default_factory=time.time)
    context: Any = None
    page: Any = None
    history: list[dict] = field(default_factory=list)

    async def close(self):
        if self.context:
            await self.context.close()
            self.context = None
            self.page = None


class Browser:
    """Playwright-based browser for page interaction."""

    def __init__(self) -> None:
        settings = get_settings()
        self.headless = settings.browser_headless
        self.timeout = settings.browser_timeout
        self._playwright: Any = None
        self._browser: Any = None
        self._sessions: dict[str, BrowserSession] = {}
        self._lock = asyncio.Lock()

    async def _ensure_browser(self):
        """Ensure browser is started."""
        if self._browser is None:
            async with self._lock:
                if self._browser is None:
                    from playwright.async_api import async_playwright

                    self._playwright = await async_playwright().start()
                    self._browser = await self._playwright.chromium.launch(
                        headless=self.headless,
                        args=["--no-sandbox", "--disable-setuid-sandbox"],
                    )

    async def open(self, url: str, profile: str | None = None) -> BrowserSession:
        """Open a validated public page in the browser and return a session."""
        validate_url(url)
        await self._ensure_browser()

        session_id = str(uuid.uuid4())

        context = await self._browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=get_settings().user_agent,
        )
        page = await context.new_page()
        page.set_default_timeout(self.timeout * 1000)

        async def _route_guard(route: Any) -> None:
            try:
                validate_url(route.request.url)
            except SSRFBlockedError:
                await route.abort("blockedbyclient")
                return
            await route.continue_()

        await page.route("**/*", _route_guard)
        await page.goto(url, wait_until="networkidle")

        session = BrowserSession(
            id=session_id,
            url=url,
            context=context,
            page=page,
        )
        self._sessions[session_id] = session
        return session

    async def interact(
        self,
        session_id: str,
        prompt: str | None = None,
        code: str | None = None,
        language: str = "bash",
        timeout: int = 30,
    ) -> dict:
        """Interact with a browser session.

        Args:
            session_id: Session ID from open()
            prompt: Natural language instruction
            code: Code to execute
            language: Language for code (bash, python, node)
            timeout: Execution timeout in seconds

        Returns:
            Result dict with action output
        """
        session = self._sessions.get(session_id)
        if not session:
            return {"error": f"Session {session_id} not found"}

        if prompt:
            return await self._handle_prompt(session, prompt, timeout)
        elif code:
            return await self._handle_code(session, code, language, timeout)
        else:
            return {"error": "Either prompt or code must be provided"}

    async def _handle_prompt(
        self, session: BrowserSession, prompt: str, timeout: int
    ) -> dict:
        """Handle a natural language interaction prompt."""
        page = session.page
        actions_taken = []

        # Use LLM to interpret the prompt and generate actions
        try:
            from .agent import LLMClient

            llm = LLMClient()

            # Get current page state
            snapshot = await self._get_page_snapshot(page)
            markdown = html_to_markdown(await page.content(), only_main_content=True)

            # Ask LLM to determine what action to take
            system_prompt = """You are a browser automation agent. Based on the user's instruction and the current page state, determine what action to take.

Available actions:
- click: Click an element (selector or text)
- fill: Fill an input field (selector, value)
- select: Select a dropdown option (selector, value)
- press: Press a key (key name)
- scroll: Scroll the page (direction: up/down, amount in pixels)
- navigate: Go to a URL (url)
- wait: Wait for selector or timeout (selector or ms)
- extract: Extract content from the page (selector optional, returns markdown)
- screenshot: Take a screenshot

Respond with a JSON array of actions to perform. Each action has a "type" and relevant parameters.

Example: [{"type": "click", "selector": "button.login"}, {"type": "extract"}]
Example: [{"type": "fill", "selector": "#email", "value": "test@example.com"}, {"type": "click", "selector": "#submit"}, {"type": "extract"}]
"""

            user_prompt = f"""Instruction: {prompt}

Current page URL: {session.url}
Current page title: {await page.title()}

Page content (truncated):
{markdown[:3000]}

Page elements (truncated):
{snapshot[:2000]}

What actions should I take? Respond with JSON only."""

            response = await llm.complete(
                user_prompt, system_prompt=system_prompt, temperature=0
            )

            # Parse actions from LLM response
            actions = self._parse_actions(response)

            results = []
            for action in actions:
                result = await self._execute_action(page, action)
                results.append(result)
                actions_taken.append(action)

                if result.get("error"):
                    break

            # Record in history
            session.history.append({
                "prompt": prompt,
                "actions": actions_taken,
                "results": results,
                "timestamp": time.time(),
            })

            return {
                "success": True,
                "actions": actions_taken,
                "results": results,
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "actions": actions_taken,
            }

    def _parse_actions(self, response: str) -> list[dict]:
        """Parse action JSON from LLM response."""
        # Try to extract JSON from the response
        try:
            # Find JSON array in response
            start = response.find("[")
            end = response.rfind("]") + 1
            if start >= 0 and end > start:
                json_str = response[start:end]
                return json.loads(json_str)
        except (json.JSONDecodeError, ValueError):
            pass
        return []

    async def _execute_action(self, page, action: dict) -> dict:
        """Execute a single browser action."""
        action_type = action.get("type", "")

        try:
            if action_type == "click":
                selector = action.get("selector", "")
                if not selector:
                    text = action.get("text", "")
                    if text:
                        await page.get_by_text(text).first.click()
                    else:
                        return {"error": "click requires selector or text"}
                else:
                    await page.click(selector)
                return {"action": "click", "selector": selector}

            elif action_type == "fill":
                selector = action.get("selector", "")
                value = action.get("value", "")
                await page.fill(selector, value)
                return {"action": "fill", "selector": selector, "value": value}

            elif action_type == "select":
                selector = action.get("selector", "")
                value = action.get("value", "")
                await page.select_option(selector, value)
                return {"action": "select", "selector": selector, "value": value}

            elif action_type == "press":
                key = action.get("key", "Enter")
                await page.keyboard.press(key)
                return {"action": "press", "key": key}

            elif action_type == "scroll":
                direction = action.get("direction", "down")
                amount = action.get("amount", 500)
                if direction == "down":
                    await page.evaluate(f"window.scrollBy(0, {amount})")
                else:
                    await page.evaluate(f"window.scrollBy(0, -{amount})")
                return {"action": "scroll", "direction": direction, "amount": amount}

            elif action_type == "navigate":
                url = action.get("url", "")
                validate_url(url)
                await page.goto(url, wait_until="networkidle")
                return {"action": "navigate", "url": url}

            elif action_type == "wait":
                selector = action.get("selector")
                ms = action.get("ms", 1000)
                if selector:
                    await page.wait_for_selector(selector, timeout=ms)
                else:
                    await page.wait_for_timeout(ms)
                return {"action": "wait", "selector": selector, "ms": ms}

            elif action_type == "extract":
                selector = action.get("selector")
                if selector:
                    element = await page.query_selector(selector)
                    if element:
                        html = await element.inner_html()
                    else:
                        html = await page.content()
                else:
                    html = await page.content()
                markdown = html_to_markdown(html, only_main_content=True)
                return {"action": "extract", "content": markdown}

            elif action_type == "screenshot":
                screenshot_bytes = await page.screenshot()
                b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
                return {"action": "screenshot", "data": b64[:100] + "..."}

            else:
                return {"error": f"Unknown action type: {action_type}"}

        except Exception as e:
            return {"action": action_type, "error": str(e)}

    async def _get_page_snapshot(self, page) -> str:
        """Get a text snapshot of the current page elements."""
        try:
            snapshot = await page.accessibility.snapshot()
            return self._format_snapshot(snapshot)
        except Exception:
            return ""

    def _format_snapshot(self, node: dict, depth: int = 0) -> str:
        """Format an accessibility snapshot into a readable string."""
        if not node:
            return ""

        lines = []
        role = node.get("role", "")
        name = node.get("name", "")
        if role or name:
            indent = "  " * depth
            lines.append(f"{indent}{role}: {name}")

        for child in node.get("children", []):
            lines.append(self._format_snapshot(child, depth + 1))

        return "\n".join(lines)

    async def _handle_code(
        self, session: BrowserSession, code: str, language: str, timeout: int
    ) -> dict:
        """Execute code in the browser session."""
        page = session.page

        if language == "python":
            # Execute as Playwright Python code
            try:
                result = await page.evaluate(code)
                return {"success": True, "result": result}
            except Exception as e:
                return {"success": False, "error": str(e)}
        else:
            # Execute as JavaScript
            try:
                result = await page.evaluate(code)
                return {"success": True, "result": result}
            except Exception as e:
                return {"success": False, "error": str(e)}

    async def close_session(self, session_id: str) -> bool:
        """Close a browser session."""
        session = self._sessions.get(session_id)
        if session:
            await session.close()
            del self._sessions[session_id]
            return True
        return False

    async def close(self):
        """Close all sessions and the browser."""
        for session_id in list(self._sessions.keys()):
            await self.close_session(session_id)

        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    def list_sessions(self) -> list[dict]:
        """List all active sessions."""
        return [
            {
                "id": s.id,
                "url": s.url,
                "created_at": s.created_at,
                "history_count": len(s.history),
            }
            for s in self._sessions.values()
        ]
