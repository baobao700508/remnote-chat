"""PID 管理单元测试。"""

import os

import pytest

from remnote_chat.pid import (
    PID_FILE,
    check_daemon,
    is_process_alive,
    read_pid,
    remove_pid,
    write_pid,
)


@pytest.fixture(autouse=True)
def clean_pid():
    """每个测试前后清理 PID 文件。"""
    remove_pid()
    yield
    remove_pid()


def test_write_and_read_pid():
    write_pid(12345)
    assert read_pid() == 12345


def test_read_pid_no_file():
    assert read_pid() is None


def test_remove_pid():
    write_pid(99999)
    assert read_pid() == 99999
    remove_pid()
    assert read_pid() is None


def test_remove_pid_no_file():
    # 不应抛出异常
    remove_pid()


def test_is_process_alive_self():
    """当前进程应该存活。"""
    assert is_process_alive(os.getpid()) is True


def test_is_process_alive_nonexistent():
    """不存在的 PID 应返回 False。"""
    # 使用一个极大的 PID，几乎不可能存在
    assert is_process_alive(999999999) is False


def test_check_daemon_running():
    """写入当前 PID，check_daemon 应返回它。"""
    write_pid(os.getpid())
    assert check_daemon() == os.getpid()


def test_check_daemon_no_pid():
    assert check_daemon() is None


def test_check_daemon_stale():
    """写入一个不存在的 PID，check_daemon 应清理并返回 None。"""
    write_pid(999999999)
    assert check_daemon() is None
    # PID 文件应被清理
    assert read_pid() is None
