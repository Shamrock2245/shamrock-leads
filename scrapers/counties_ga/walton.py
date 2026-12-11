"""
Walton County (GA) Arrest Scraper.
Uses direct XML feed.
"""

from scrapers.xml_feed_base import XMLFeedBaseScraper

class WaltonScraper(XMLFeedBaseScraper):
    SOURCE_CONTRACT_VALIDATED = False
    SOURCE_CONTRACT_REASON = (
        "Legacy XMLFeedBaseScraper emitted empty-name rows with synthetic unix-timestamp "
        "booking keys (_1776...); requires verified Walton GA source contract."
    )
    @property
    def county(self) -> str:
        return "Walton"
        
    @property
    def state(self) -> str:
        return "GA"

    @property
    def feed_url(self) -> str:
        return "https://wcso.waltoncountyga.gov/jailroster.xml"
