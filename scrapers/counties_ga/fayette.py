"""
Fayette County (GA) Arrest Scraper.
Uses InteropWeb base class.
"""
from scrapers.interopweb_base import InteropWebBaseScraper

class FayetteScraper(InteropWebBaseScraper):
    SOURCE_CONTRACT_VALIDATED = False
    SOURCE_CONTRACT_REASON = (
        "Legacy InteropWebBaseScraper shifted columns on lookup.fayettesheriff.org, "
        "emitting 'Statute'/'City/State/Zip:' names and multiline synthetic booking keys."
    )
    @property
    def county(self) -> str:
        return "Fayette"
        
    @property
    def state(self) -> str:
        return "GA"

    @property
    def portal_url(self) -> str:
        return "https://lookup.fayettesheriff.org/inmatelookup.php"
