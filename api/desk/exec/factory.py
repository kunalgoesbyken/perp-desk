from typing import Literal

from psycopg_pool import AsyncConnectionPool

from desk import config
from desk.config import Network
from desk.exec.paper import PaperVenue
from desk.exec.venue import Venue

KeyRole = Literal["service", "cli"]


class VenueUnavailable(Exception):
    pass


def build_venue(network: Network, pool: AsyncConnectionPool, role: KeyRole) -> Venue:
    net = config.networks().networks[network]
    index = net.service_api_key_index if role == "service" else net.cli_api_key_index
    if net.venue == "paper":
        return PaperVenue(pool, index)
    raise VenueUnavailable(f"the {net.venue} venue for {network} is not built yet (phase 4b)")
