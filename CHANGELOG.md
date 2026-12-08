# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-08

### Added
- Price-time priority matching engine (FIFO within a price level), trade
  price always the maker's price.
- Order types: limit and market; time-in-force: GTC, IOC, FOK.
  FOK orders are pre-checked against crossable quantity and rejected
  whole with the book untouched when quantity is insufficient.
- Partial fills for both maker and taker; GTC remainders rest, IOC and
  market remainders are cancelled, market orders on an empty book are
  rejected.
- Order cancellation and order-state tracking
  (`open` / `partially_filled` / `filled` / `cancelled` / `rejected`).
- Trade records with price, quantity, buy/sell order ids and
  maker/taker ids.
- Aggregated depth snapshots (quantity and order count per price level),
  best bid/ask and spread helpers.
- Integer-cent prices (no floats anywhere) and integer quantities.
- 34 unit tests (stdlib `unittest`, zero dependencies) covering matching
  priority, partial fills, FOK/IOC semantics, empty-book market orders,
  cancellation, depth snapshots and validation.
