"""
Sumter County (GA) Arrest Scraper.
Uses SmartCOPBaseScraper.
"""
from scrapers.smartcop_base import SmartCOPBaseScraper

class SumterScraper(SmartCOPBaseScraper):
    SOURCE_CONTRACT_VALIDATED = False
    SOURCE_CONTRACT_REASON = (
        "Pointed at Sumter FL (portal.sumtercountysheriff.org) via legacy SmartCOPBaseScraper "
        "which scrapes layout chrome ('Sorted By:') and synthesizes booking keys."
    )
    @property
    def county(self) -> str:
        return "Sumter"
        
    @property
    def state(self) -> str:
        return "GA"

    @property
    def portal_url(self) -> str:
        return "https://portal.sumtercountysheriff.org/smartwebclient/jail.aspx"
