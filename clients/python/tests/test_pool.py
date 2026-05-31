"""Unit tests for the endpoint pool itself."""

from __future__ import annotations

import pytest

from aegis_client._pool import EndpointPool


def test_rejects_empty_endpoint_list():
    with pytest.raises(ValueError):
        EndpointPool([])


def test_round_robin_advances_cursor():
    pool = EndpointPool(["a:1", "b:2", "c:3"])
    try:
        first = pool.current_channel()
        pool.mark_current_failed()
        second = pool.current_channel()
        assert first is not second
        pool.mark_current_failed()
        third = pool.current_channel()
        assert third is not first and third is not second
        pool.mark_current_failed()
        # Wraps around.
        assert pool.current_channel() is first
    finally:
        pool.close()


def test_endpoints_property_round_trips():
    pool = EndpointPool(["a:1", "b:2"])
    try:
        assert pool.endpoints == ["a:1", "b:2"]
        assert pool.size == 2
    finally:
        pool.close()
