"""Only in-process services and stubbed engines are used for Work Eval."""
import socket

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    attempted = []

    def block(original):
        def guarded(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                attempted.append(sock.family)
                raise AssertionError("Work Eval 禁止网络请求")
            return original(sock, address)
        return guarded

    monkeypatch.setattr(socket.socket, "connect", block(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", block(socket.socket.connect_ex))
    yield
    assert not attempted, "有未隔离的网络调用"
