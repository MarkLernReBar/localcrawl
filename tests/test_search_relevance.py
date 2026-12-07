"""Unit tests for search relevance + Bing URL unwrapping (no network)."""

from __future__ import annotations

from localcrawl.core.searcher import (
    SearchResult,
    extract_query_signals,
    filter_relevant_results,
    normalize_serp_display_url,
    results_are_relevant,
    unwrap_bing_redirect,
)


def test_unwrap_bing_redirect_a1_base64():
    # https://www.zoominfo.com/c/charlotte-russe/11622208 encoded as a1+base64
    payload = "aHR0cHM6Ly93d3cuem9vbWluZm8uY29tL2MvcGljL2NoYXJsb3R0ZS1ydXNzZS8xMTYyMjIwOA=="
    url = (
        "https://www.bing.com/ck/a?!&&p=deadbeef&u=a1"
        + payload.replace("=", "")
        + "&ntb=1"
    )
    # Our decoder pads; encode without padding like Bing often does
    unpadded = payload.rstrip("=")
    url = f"https://www.bing.com/ck/a?!&&p=x&u=a1{unpadded}&ntb=1"
    assert unwrap_bing_redirect(url).startswith("https://www.zoominfo.com/")


def test_normalize_serp_display_url_breadcrumbs():
    dirty = "https://en.wikipedia.org › wiki › Box_jellyfish"
    assert normalize_serp_display_url(dirty) == "https://en.wikipedia.org/wiki/Box_jellyfish"


def test_extract_quoted_phrase_and_tokens():
    phrases, tokens = extract_query_signals(
        '"Charlotte Russe" retail information security team Splunk'
    )
    assert "Charlotte Russe" in phrases
    assert "splunk" in tokens
    assert "russe" in tokens


def test_rejects_first_token_bing_garbage():
    query = '"Charlotte Russe" retail information security team Splunk'
    junk = [
        SearchResult(
            title="Charlotte, North Carolina - Wikipedia",
            url="https://en.wikipedia.org/wiki/Charlotte,_North_Carolina",
            snippet="Charlotte is the most populous city in North Carolina.",
        ),
        SearchResult(
            title="Home - City of Charlotte",
            url="https://www.charlottenc.gov/",
            snippet="Official city site",
        ),
    ]
    assert results_are_relevant(query, junk) is False


def test_accepts_on_topic_results():
    query = '"Charlotte Russe" retail Splunk'
    good = [
        SearchResult(
            title="Charlotte Russe (retailer) - Wikipedia",
            url="https://en.wikipedia.org/wiki/Charlotte_Russe_(retailer)",
            snippet="Charlotte Russe was an American clothing retail chain.",
        ),
        SearchResult(
            title="Careers – Charlotte Russe",
            url="https://charlotterusse.com/pages/careers",
            snippet="Join the Charlotte Russe retail team.",
        ),
    ]
    assert results_are_relevant(query, good) is True


def test_rejects_box_jellyfish_for_security_query():
    query = '"Charlotte Russe" retail information security team Splunk'
    jelly = [
        SearchResult(
            title="Box Jellyfish| The Truth Behind The Most Poisonous Animal",
            url="https://www.wildlifenomads.com/blog/box-jellyfish-facts",
            snippet="The box jellyfish is more than just a drifting jelly",
        )
    ]
    assert results_are_relevant(query, jelly) is False


def test_rejects_domain_substring_false_positive():
    query = "Stew Leonard's Microsoft Sentinel"
    mixed = [
        SearchResult(
            title="Corned beef and cabbage",
            url="https://www.keenesentinel.com/news/local/corned-beef",
            snippet="Anyone been to Stew Leonards?",
        ),
        SearchResult(
            title="What is Microsoft Sentinel SIEM?",
            url="https://learn.microsoft.com/en-us/azure/sentinel/overview",
            snippet="Microsoft Sentinel is a cloud-native SIEM.",
        ),
    ]
    kept = filter_relevant_results(query, mixed)
    assert all("keenesentinel" not in (r.url or "") for r in kept)
    assert any("azure/sentinel" in (r.url or "") for r in kept)


def test_rejects_unrelated_serp_for_single_token():
    query = "OpenAI"
    junk = [
        SearchResult(
            title="Adelaide Airport | Flight Information",
            url="https://www.adelaideairport.com.au/",
            snippet="Flight information and parking",
        )
    ]
    assert results_are_relevant(query, junk) is False
    good = [
        SearchResult(
            title="OpenAI",
            url="https://openai.com/",
            snippet="OpenAI is an AI research company",
        )
    ]
    assert results_are_relevant(query, good) is True
