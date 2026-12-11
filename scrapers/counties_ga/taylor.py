"""
Taylor County (GA) Arrest Scraper.
Uses SmartCOPBaseScraper.
"""
from scrapers.smartcop_base import SmartCOPBaseScraper

class TaylorScraper(SmartCOPBaseScraper):
    SOURCE_CONTRACT_VALIDATED = False
    SOURCE_CONTRACT_REASON = (
        "Pointed at Taylor FL (smartcop.taylorsheriff.org) via legacy SmartCOPBaseScraper "
        "which scrapes layout chrome ('Sorted By:') and synthesizes booking keys."
    )
    @property
    def county(self) -> str:
        return "Taylor"
        
    @property
    def state(self) -> str:
        return "GA"

    @property
    def portal_url(self) -> str:
        return "http://smartcop.taylorsheriff.org:8989/SmartWEBClient/Jail.aspx"
