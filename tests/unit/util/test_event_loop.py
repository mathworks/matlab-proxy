# Copyright 2026 The MathWorks, Inc.

import asyncio

from matlab_proxy.util.event_loop import (
    _ignore_proactor_connection_reset,
    get_event_loop,
)


class TestGetEventLoop:
    def test_returns_running_loop_when_one_exists(self, mocker):
        mock_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        mocker.patch("asyncio.get_running_loop", return_value=mock_loop)

        result = get_event_loop()

        assert result is mock_loop

    def test_returns_existing_loop_when_no_running_loop(self, mocker):
        mock_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        mock_loop.is_closed.return_value = False
        mocker.patch("asyncio.get_running_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.get_event_loop", return_value=mock_loop)

        result = get_event_loop()

        assert result is mock_loop

    def test_creates_new_loop_when_existing_loop_is_closed(self, mocker):
        closed_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        closed_loop.is_closed.return_value = True
        new_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)

        mocker.patch("asyncio.get_running_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.get_event_loop", return_value=closed_loop)
        mocker.patch("asyncio.new_event_loop", return_value=new_loop)
        mock_set = mocker.patch("asyncio.set_event_loop")

        result = get_event_loop()

        assert result is new_loop
        mock_set.assert_called_once_with(new_loop)

    def test_creates_new_loop_when_get_event_loop_raises(self, mocker):
        new_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)

        mocker.patch("asyncio.get_running_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.get_event_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.new_event_loop", return_value=new_loop)
        mock_set = mocker.patch("asyncio.set_event_loop")

        result = get_event_loop()

        assert result is new_loop
        mock_set.assert_called_once_with(new_loop)

    def test_creates_new_loop_on_windows(self, mocker):
        new_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)

        mocker.patch("asyncio.get_running_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.get_event_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.new_event_loop", return_value=new_loop)
        mock_set = mocker.patch("asyncio.set_event_loop")
        mocker.patch("matlab_proxy.util.system.is_windows", return_value=True)

        result = get_event_loop()

        assert result is new_loop
        mock_set.assert_called_once_with(new_loop)

    def test_installs_connection_reset_handler_on_windows(self, mocker):
        new_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        new_loop.get_exception_handler.return_value = None

        mocker.patch("asyncio.get_running_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.get_event_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.new_event_loop", return_value=new_loop)
        mocker.patch("asyncio.set_event_loop")
        mocker.patch("matlab_proxy.util.system.is_windows", return_value=True)

        get_event_loop()

        new_loop.set_exception_handler.assert_called_once_with(
            _ignore_proactor_connection_reset
        )

    def test_keeps_existing_exception_handler(self, mocker):
        existing_handler = mocker.MagicMock()
        new_loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        new_loop.get_exception_handler.return_value = existing_handler

        mocker.patch("asyncio.get_running_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.get_event_loop", side_effect=RuntimeError)
        mocker.patch("asyncio.new_event_loop", return_value=new_loop)
        mocker.patch("asyncio.set_event_loop")
        mocker.patch("matlab_proxy.util.system.is_windows", return_value=True)

        get_event_loop()

        new_loop.set_exception_handler.assert_not_called()


class TestIgnoreProactorConnectionReset:
    @staticmethod
    def _call_connection_lost():
        pass

    def test_ignores_connection_reset_in_call_connection_lost(self, mocker):
        loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        context = {
            "message": "Exception in callback",
            "exception": ConnectionResetError(10054, "forcibly closed"),
            "handle": asyncio.Handle(self._call_connection_lost, (), loop),
        }

        _ignore_proactor_connection_reset(loop, context)

        loop.default_exception_handler.assert_not_called()

    def test_passes_other_errors_to_default_handler(self, mocker):
        loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        context = {
            "message": "Exception in callback",
            "exception": ValueError("unrelated"),
            "handle": asyncio.Handle(self._call_connection_lost, (), loop),
        }

        _ignore_proactor_connection_reset(loop, context)

        loop.default_exception_handler.assert_called_once_with(context)

    def test_passes_connection_reset_elsewhere_to_default_handler(self, mocker):
        loop = mocker.MagicMock(spec=asyncio.AbstractEventLoop)
        context = {
            "message": "Exception in callback",
            "exception": ConnectionResetError(10054, "forcibly closed"),
        }

        _ignore_proactor_connection_reset(loop, context)

        loop.default_exception_handler.assert_called_once_with(context)
