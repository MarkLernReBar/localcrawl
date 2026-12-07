"""Agent module — LLM-powered autonomous extraction with structured output."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..config import ScrapeOptions, get_settings
from .scraper import Scraper
from .url_safety import validate_urls


@dataclass
class ExtractJob:
    """An agent extraction job."""

    id: str
    prompt: str
    urls: list[str] = field(default_factory=list)
    schema: dict | None = None
    status: str = "pending"
    result: Any = None
    error: str | None = None
    started_at: float = 0
    completed_at: float = 0

    @property
    def elapsed_ms(self) -> int:
        if self.completed_at:
            return int((self.completed_at - self.started_at) * 1000)
        return int((time.time() - self.started_at) * 1000)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
        }


class LLMClient:
    """LLM client supporting multiple providers."""

    def __init__(self, provider: str | None = None):
        settings = get_settings()
        self.provider = provider or settings.llm_provider
        self.api_key = settings.llm_api_key
        self.model = settings.llm_model
        self.base_url = settings.llm_base_url

    async def complete(
        self,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 4000,
        response_format: dict | None = None,
    ) -> str:
        """Complete a prompt using the configured LLM provider."""
        if self.provider == "openai":
            return await self._complete_openai(
                prompt, system_prompt, temperature, max_tokens, response_format
            )
        elif self.provider == "anthropic":
            return await self._complete_anthropic(
                prompt, system_prompt, temperature, max_tokens
            )
        else:
            raise ValueError(f"Unknown LLM provider: {self.provider}")

    async def _complete_openai(
        self,
        prompt: str,
        system_prompt: str | None,
        temperature: float,
        max_tokens: int,
        response_format: dict | None,
    ) -> str:
        """Complete using OpenAI Responses API (preferred) with completions fallback."""
        import logging
        logger = logging.getLogger("localcrawl.agent")

        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=self.api_key, base_url=self.base_url)

        instructions = system_prompt or ""
        if response_format:
            instructions += "\n\nReturn ONLY valid JSON."

        # Try the Responses API first (preferred for gpt-5.x and newer)
        try:
            kwargs: dict = {
                "model": self.model,
                "input": prompt,
                "max_output_tokens": max(max_tokens, 16),
            }
            if instructions:
                kwargs["instructions"] = instructions
            if response_format:
                # Responses API uses text.format for structured output
                kwargs["text"] = {"format": response_format}

            # temperature is not supported by some newer models (e.g. gpt-5.x)
            # Try with it first, fall back without
            try:
                kwargs["temperature"] = temperature
                response = await client.responses.create(**kwargs)
            except Exception as temp_err:
                if "temperature" in str(temp_err).lower():
                    del kwargs["temperature"]
                    response = await client.responses.create(**kwargs)
                else:
                    raise
            return response.output_text or ""
        except Exception as resp_err:
            logger.warning(
                "Responses API failed, falling back to chat.completions: %s",
                resp_err,
            )

        # Fallback to chat.completions for older models / compatible providers
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        chat_kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
        }
        if response_format:
            chat_kwargs["response_format"] = response_format

        # Try with temperature, then without
        try:
            chat_kwargs["temperature"] = temperature
            chat_kwargs["max_completion_tokens"] = max_tokens
            response = await client.chat.completions.create(**chat_kwargs)
        except Exception:
            try:
                del chat_kwargs["temperature"]
                response = await client.chat.completions.create(**chat_kwargs)
            except Exception:
                del chat_kwargs["max_completion_tokens"]
                chat_kwargs["max_tokens"] = max_tokens
                response = await client.chat.completions.create(**chat_kwargs)
        return response.choices[0].message.content or ""

    async def _complete_anthropic(
        self,
        prompt: str,
        system_prompt: str | None,
        temperature: float,
        max_tokens: int,
    ) -> str:
        """Complete using Anthropic API."""
        from anthropic import AsyncAnthropic

        client = AsyncAnthropic(api_key=self.api_key)

        messages = [{"role": "user", "content": prompt}]

        response = await client.messages.create(
            model=self.model,
            messages=messages,
            system=system_prompt or "",
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return response.content[0].text if response.content else ""


class Agent:
    """LLM-powered autonomous extraction agent."""

    def __init__(self) -> None:
        self.llm = LLMClient()
        self.scraper = Scraper()
        self._jobs: dict[str, ExtractJob] = {}

    async def extract(
        self,
        prompt: str,
        urls: list[str] | None = None,
        schema: dict | None = None,
        wait: bool = True,
        max_pages: int = 10,
    ) -> ExtractJob:
        """Run an agent extraction job.

        Args:
            prompt: What to extract (natural language)
            urls: Starting URLs (if None, agent will search)
            schema: JSON schema for structured output
            wait: If True, wait for completion
            max_pages: Max pages to process

        Returns:
            ExtractJob with results
        """
        validated_urls = validate_urls(urls) if urls else []
        job = ExtractJob(
            id=str(uuid.uuid4()),
            prompt=prompt,
            urls=validated_urls,
            schema=schema,
        )
        self._jobs[job.id] = job

        if wait:
            await self._run_extraction(job, max_pages)
        else:
            asyncio.create_task(self._run_extraction(job, max_pages))

        return job

    def get_job(self, job_id: str) -> ExtractJob | None:
        return self._jobs.get(job_id)

    async def _run_extraction(self, job: ExtractJob, max_pages: int) -> None:
        """Execute the extraction job."""
        job.status = "active"
        job.started_at = time.time()

        try:
            # Step 1: Gather content from URLs (or search)
            pages_content: list[dict] = []

            if job.urls:
                # Scrape provided URLs
                options = ScrapeOptions(formats=["markdown"], only_main_content=True)
                results = await self.scraper.scrape_batch(job.urls[:max_pages], options)
                for result in results:
                    if result.success and result.markdown:
                        pages_content.append({
                            "url": result.url,
                            "content": result.markdown[:6000],
                        })
            else:
                # Search for relevant pages using smart router
                from .searcher import SearchRouter

                router = SearchRouter()
                search_results = await router.search(job.prompt, limit=max_pages, scrape=True)
                for search_res in search_results:
                    if search_res.content:
                        pages_content.append(
                            {
                                "url": search_res.url,
                                "content": search_res.content[:6000],
                            }
                        )

            if not pages_content:
                job.status = "failed"
                job.error = "No content found to extract from"
                job.completed_at = time.time()
                return

            # Step 2: Use LLM to extract structured data
            combined_content = "\n\n---\n\n".join(
                f"URL: {p['url']}\nContent:\n{p['content']}" for p in pages_content
            )

            # Truncate to fit context window
            if len(combined_content) > 50000:
                combined_content = combined_content[:50000] + "\n[...truncated...]"

            if job.schema:
                system_prompt = (
                    "You are a data extraction agent. Extract structured data from "
                    "the provided web page content according to the JSON schema. "
                    "Return ONLY valid JSON that matches the schema. Do not include "
                    "any other text or explanation."
                )
                user_prompt = (
                    f"Extraction request: {job.prompt}\n\n"
                    f"JSON Schema:\n{json.dumps(job.schema, indent=2)}\n\n"
                    f"Web page content:\n{combined_content}\n\n"
                    f"Return JSON matching the schema:"
                )
                response = await self.llm.complete(
                    user_prompt,
                    system_prompt=system_prompt,
                    temperature=0,
                    max_tokens=4000,
                    response_format={"type": "json_object"},
                )
            else:
                system_prompt = (
                    "You are a data extraction agent. Extract the requested "
                    "information from the provided web page content. Return the "
                    "results as structured JSON."
                )
                user_prompt = (
                    f"Extraction request: {job.prompt}\n\n"
                    f"Web page content:\n{combined_content}\n\n"
                    f"Return the extracted data as JSON:"
                )
                response = await self.llm.complete(
                    user_prompt,
                    system_prompt=system_prompt,
                    temperature=0,
                    max_tokens=4000,
                    response_format={"type": "json_object"},
                )

            # Parse the response
            try:
                job.result = json.loads(response)
            except json.JSONDecodeError:
                # Try to extract JSON from the response
                start = response.find("{")
                end = response.rfind("}") + 1
                if start >= 0 and end > start:
                    job.result = json.loads(response[start:end])
                else:
                    job.result = {"raw_response": response}

            job.status = "completed"
            job.completed_at = time.time()

        except Exception as e:
            job.status = "failed"
            job.error = str(e)
            job.completed_at = time.time()

    async def close(self) -> None:
        await self.scraper.close()
