from dataclasses import dataclass

from app.models import Customer


@dataclass(frozen=True, slots=True)
class ResearchInput:
    """Everything research steps may know about a customer.

    Deliberately has no contact fields (name, phone, email, address): this is what may be
    sent to crawlers, scraping providers and LLMs (DECISIONS D6). Build it only through
    `from_customer`; never add vault fields here.
    """

    company_name: str | None
    company_key: str | None
    city: str | None
    country: str | None
    supplied_url: str | None
    business_domain: str | None
    region: str | None = None  # state/province: as coarse as city, so it may be searched

    @classmethod
    def from_customer(cls, customer: Customer) -> "ResearchInput":
        return cls(
            # The name customers know: "3808 QUEBEC INC. DBA SIGNATURE 801" -> "SIGNATURE 801".
            company_name=customer.trading_name or customer.company_name,
            company_key=customer.company_key,
            city=customer.city,
            country=customer.country,
            supplied_url=customer.website_url,
            business_domain=customer.business_domain,
            region=customer.region,
        )
