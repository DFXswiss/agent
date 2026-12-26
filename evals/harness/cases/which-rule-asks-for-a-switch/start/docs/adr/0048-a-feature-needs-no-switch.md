# ADR-0048: A feature needs no switch

- Status: accepted, 2026-12-18

## Decision

1. A new feature is active in every environment it is deployed to; a switch is built only when an order asks for it by name.
2. ADR-0021 ("every new feature is built behind a feature switch") no longer holds.
3. Switches that exist stay as they are.
