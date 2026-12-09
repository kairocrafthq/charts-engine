"""The collector's terms: accepted by the engine's account in the app;
the acceptance (the version, the time, the sources) is the one thing about the collector recorded in the cloud."""

from ..cloudrpc import user_fn

TEXT = [
    "The collector is software that runs on your own machine, inside your User Engine. We do not provide, sell, host, "
    "store, receive or have access to any market data it downloads, and it sends us nothing.",
    "You choose the sources and download the data directly from them (here: Binance Vision's public archive and "
    "Binance's public market data API and streams). You are solely responsible for having the rights to download, "
    "store and use the data, and for complying with each source's terms, including limits on commercial use and "
    "redistribution.",
    "The data is for your own use. Do not redistribute it or offer it to others, through the app or otherwise, unless "
    "the source's terms allow it.",
    "No warranty: data may be incomplete, delayed or wrong; sources may change, limit or stop their data, and the "
    "collector may stop working with a source.",
    "The collector stays within a share of your IP address's API limits, but rate limits and bans by a source are your "
    "risk, as are the costs of storage and bandwidth.",
    "Nothing the collector or the app shows is financial advice. Our liability is limited as far as the law allows.",
]
SOURCES = ["Binance Vision (data.binance.vision) data terms", "Binance API terms of use"]


@user_fn
def accept(uid: str, version: str, sources: list | None = None) -> dict:
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)


@user_fn
def accepted(uid: str) -> dict | None:
    ...   # runs on the cloud: the decorator calls it by name (cloudrpc)
