"""Logical network operations (Premium/Quantum)."""

from __future__ import annotations

from ..core.registry import Effect, operation


@operation("ce.networks.list", Effect.READ, tool="list_networks", min_profile="full")
def list_networks(ctx) -> dict:
    """List logical networks (Premium/Quantum: Ethernet, Modbus Plus, Fipway)
    with their IP service configuration where available."""
    return ctx.ce.list_networks()


@operation("ce.networks.add", Effect.EDIT_SESSION, tool="add_network", min_profile="full")
def add_network(ctx, name: str, family: str) -> dict:
    """Create a logical network (Premium/Quantum platforms; family e.g.
    'Ethernet'). On M340/M580, configure communication on modules/DTMs
    instead."""
    return ctx.ce.add_network(name, family)


@operation("ce.networks.set_ip", Effect.EDIT_SESSION, tool="set_network_ip", min_profile="full")
def set_network_ip(ctx, name: str, ip_address: str, subnet_mask: str, gateway: str) -> dict:
    """Set the static IP configuration of a logical Ethernet network."""
    return ctx.ce.set_network_ip(name, ip_address, subnet_mask, gateway)
