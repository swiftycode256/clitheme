# Copyright © 2023-2026 swiftycode

# This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program. If not, see <https://www.gnu.org/licenses/>.

import sys
import os
import time
import ctypes
import io
import re
import threading
import subprocess
from ctypes import wintypes
from typing import Optional, Any, List, Tuple, Union
from ... import _globalvar
from ._base_template import BaseHandler, command_failed
from ._windows_headers import *

# spell-checker:ignore HPCON STARTF STARTUPINFOEX

def errmsg() -> str:
    # Last error code (must be retrieved before calling other functions)
    errcode=ctypes.get_last_error()
    def format_message(language_id: int) -> Optional[str]:
        buffer = ctypes.create_unicode_buffer(1024)
        result = kernel32.FormatMessageW(
            FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
            None, # lpSource: None for system error
            errcode,
            language_id, # dwLanguageId: 0 to use system language
            buffer,
            ctypes.sizeof(buffer) // ctypes.sizeof(wintypes.WCHAR),
            None # Arguments: None for this one
        )
        return buffer.value if result!=0 else None
    # Determine Language ID to use
    for locale in _globalvar.get_locale():
        if locale in ('en-US', 'en_US', 'zh-CN', 'zh_CN'):
            # LocaleNameToLCID only accepts names like "en-US"
            target_locale=kernel32.LocaleNameToLCID(locale.replace('_', '-'), 0)
            break
    else: target_locale=kernel32.LocaleNameToLCID('en-US', 0)
    # Retrieve message
    message=format_message(target_locale) if target_locale!=0 else None
    # Messages in the target language might not be installed on the system; use system language instead
    if message==None: message=format_message(0)
    if message!=None: return message.replace("%1", "[command]")
    else: return f"(Unknown error {errcode})"

def w_assert(condition, msg: Optional[str]=None):
    if not condition:
        raise OSError(errmsg() if msg==None else msg)

def _is_console(handle) -> bool:
    # Console handles are the only handles that support GetConsoleMode
    # (Pipes, files, and devices such as NUL are not consoles)
    mode=wintypes.DWORD()
    return bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)))

class WindowsHandler(BaseHandler):
    # Use a longer interval to capture a fuller block of output
    poll_interval=0.025

    def __init__(self, command: List):
        """
        Perform init

        - Open terminal pipes and pseudo console
        - Set initial window size
        - Initialize process
        - Snapshot of initial attributes
        - Set term attributes for first time
        - Add signal handlers
        """
        ## Create communication channels
        inputReadSide = wintypes.HANDLE()
        inputWriteSide = wintypes.HANDLE()
        outputReadSide = wintypes.HANDLE()
        outputWriteSide = wintypes.HANDLE()
        # https://learn.microsoft.com/en-us/windows/win32/procthread/creating-a-child-process-with-redirected-input-and-output
        # Make pipes inheritable first
        sa = SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
        sa.bInheritHandle = True # VERY Important!
        sa.lpSecurityDescriptor = None
        # Create input pipe
        w_assert(kernel32.CreatePipe(ctypes.byref(inputReadSide), ctypes.byref(inputWriteSide), ctypes.byref(sa), 0))
        # Create output pipe
        w_assert(kernel32.CreatePipe(ctypes.byref(outputReadSide), ctypes.byref(outputWriteSide), ctypes.byref(sa), 0))
        # [Optional] Disable inheritance for parent process handles to prevent issues
        w_assert(kernel32.SetHandleInformation(outputReadSide, HANDLE_FLAG_INHERIT, 0))
        w_assert(kernel32.SetHandleInformation(inputWriteSide, HANDLE_FLAG_INHERIT, 0))

        self.stdin_fd=inputWriteSide
        self.stdout_fd=outputReadSide
        self.stdin_closed=False # stdin_fd must only be closed once
        self._stdin_close_lock=threading.Lock()
        # High surrogate of a UTF-16 surrogate pair that is split across console input reads
        self._pending_surrogate=''
        self.console_handle: Optional[wintypes.HANDLE]=None # HPCON; None when using regular pipes
        self.last_terminal_size=None

        ## Set startup info
        si = STARTUPINFOEX()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEX)
        # Handle piped/redirected stdout/stdin (anything that is not a console, e.g. pipes and files)
        stdin_handle, stdout_handle=self._get_std_handles()
        self.input_is_pipe=not _is_console(stdin_handle)
        use_pipes=self.input_is_pipe or not _is_console(stdout_handle)
        pipe_thread=None
        if use_pipes:
            # [Use regular pipe instead]
            # (Don't create a pseudoconsole: it would read from the same input pipe as the process and write to its output pipe)
            if self.input_is_pipe:
                def pipe_forward():
                    # Forward stdin to subprocess pipe
                    while True:
                        data=self.read_stdin()
                        if data==b'': # pipe is closed
                            # Very important! Close the pipe when done
                            self._close_stdin_fd()
                            break
                        self._write_data(inputWriteSide, data)
                pipe_thread=threading.Thread(target=pipe_forward, daemon=True)
            si.StartupInfo.hStdInput=inputReadSide
            si.StartupInfo.hStdOutput=outputWriteSide
            si.StartupInfo.hStdError=outputWriteSide
            si.StartupInfo.dwFlags=STARTF_USESTDHANDLES # use std handles specified above
            self.init_out_seq_left=0
        else:
            # [Use pseudoconsole]
            try:
                host_size=os.get_terminal_size()
                term_size = COORD(host_size.columns, host_size.lines)
                self.last_terminal_size=(host_size.columns, host_size.lines)
            except OSError:
                term_size = COORD(80,24)
            ## Create pseudo console
            self.console_handle = wintypes.HANDLE() # HPCON
            w_assert(kernel32.CreatePseudoConsole(
                    term_size,
                    inputReadSide,
                    outputWriteSide,
                    PSEUDOCONSOLE_INHERIT_CURSOR, # Don't clear the screen
                    ctypes.byref(self.console_handle)
            )==S_OK, "CreatePseudoConsole failed")
            # The pseudoconsole has its own copies of these handles; close ours so that the process doesn't inherit them
            kernel32.CloseHandle(inputReadSide)
            kernel32.CloseHandle(outputWriteSide)
            # region: Initialize lpAttributeList
            # Determine the size required for the list
            bytesRequired = ctypes.c_size_t()
            # [Returns error in first call]
            kernel32.InitializeProcThreadAttributeList(
                None,  # NULL pointer to get required size
                1,     # dwAttributeCount (1 attribute)
                0,     # dwFlags
                ctypes.byref(bytesRequired)
            )
            # Allocate memory to represent the list
            si.lpAttributeList = kernel32.HeapAlloc(kernel32.GetProcessHeap(), 0, bytesRequired)
            w_assert(si.lpAttributeList, "Cannot allocate lpAttributeList")
            # Initialize the list memory location
            w_assert(kernel32.InitializeProcThreadAttributeList(
                si.lpAttributeList,
                1,     # dwAttributeCount (1 attribute)
                0,     # dwFlags
                ctypes.byref(bytesRequired)
            ))
            # endregion
            # Set the pseudoconsole information into attribute list
            w_assert(kernel32.UpdateProcThreadAttribute(
                si.lpAttributeList,
                0,  # dwFlags
                PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                self.console_handle,
                ctypes.sizeof(self.console_handle),
                None,  # lpPreviousValue
                None   # lpReturnSize
            ))
            # The Pseudoconsole outputs these sets of control sequences before process output:
            # 1. Query cursor position, when PSEUDOCONSOLE_INHERIT_CURSOR is specified
            # 2. Setup additional console modes (e.g. Focus event reporting, UTF-8 edit mode)
            # These set of sequences are VERY important and MUST be directly written to output!
            self.init_out_seq_left=2
        # Additionally, each sequence causes the console to emit a corresponding input sequence
        self.init_in_seq_left=self.init_out_seq_left

        ## Start process

        pi = PROCESS_INFORMATION()
        try:
            w_assert(kernel32.CreateProcessW(
                None,  # lpApplicationName
                # Quote and escape arguments using the rules of the Microsoft C runtime
                subprocess.list2cmdline(command),  # lpCommandLine
                None,  # lpProcessAttributes
                None,  # lpThreadAttributes
                True, # bInheritHandles: VERY Important!
                EXTENDED_STARTUPINFO_PRESENT, # dwCreationFlags
                None,  # lpEnvironment
                None,  # lpCurrentDirectory
                ctypes.byref(si),  # lpStartupInfo
                ctypes.byref(pi)  # lpProcessInformation
            ))
        except Exception as exc:
            raise command_failed(str(exc)) from exc
        self.process_pid=int(pi.dwProcessId)
        self.process_handle=pi.hProcess
        kernel32.CloseHandle(pi.hThread) # Not used
        if use_pipes:
            # Close the process's ends of the pipes; the process has its own copies
            kernel32.CloseHandle(inputReadSide)
            kernel32.CloseHandle(outputWriteSide)
        if pipe_thread!=None: pipe_thread.start()
        ## Set terminal attributes
        # Save initial attributes
        self.prev_attrs=self.get_term_attrs()
        # Update terminal attributes
        attrs=self.get_term_attrs(make_raw=True)
        if attrs!=None: self.set_host_term_attrs(attrs)

        # The last line of console output might end with '\r'
        # In this case, output '\n' when exiting
        self.ends_with_R=False

    def _get_std_handles(self) -> Tuple[wintypes.HANDLE, wintypes.HANDLE]:
        stdin_handle=kernel32.GetStdHandle(STD_INPUT_HANDLE)
        w_assert(stdin_handle!=INVALID_HANDLE_VALUE)
        stdout_handle=kernel32.GetStdHandle(STD_OUTPUT_HANDLE)
        w_assert(stdout_handle!=INVALID_HANDLE_VALUE)
        return (stdin_handle, stdout_handle)
    def _read_data(self, handle: wintypes.HANDLE) -> bytes:
        buf=ctypes.create_string_buffer(io.DEFAULT_BUFFER_SIZE)
        bytes_read=wintypes.DWORD()
        try: 
            w_assert(kernel32.ReadFile(handle, ctypes.byref(buf), ctypes.sizeof(buf), ctypes.byref(bytes_read), None))
            # Use buf.raw: buf.value stops at the first null character
            return buf.raw[:bytes_read.value]
        except OSError: return b''
    def _write_file(self, handle: wintypes.HANDLE, data: bytes):
        bytes_written=wintypes.DWORD()
        while len(data)>0:
            buf=ctypes.create_string_buffer(data, len(data))
            w_assert(kernel32.WriteFile(handle, ctypes.byref(buf), len(data), ctypes.byref(bytes_written), None))
            if bytes_written.value==0: break
            data=data[bytes_written.value:]
    def _write_data(self, handle: wintypes.HANDLE, data: Union[bytes, str]):
        try:
            if _is_console(handle): # str
                try:
                    if type(data)==bytes: data=data.decode('utf-8')
                    buf=ctypes.create_unicode_buffer(data) # type: ignore
                    w_assert(kernel32.WriteConsoleW(handle,
                            ctypes.byref(buf),
                            len(buf)-1, # Don't write the terminating null character
                            None, None))
                except UnicodeDecodeError:
                    self._write_file(handle, data) # type: ignore
            else: # Pipes, files, and other devices: bytes
                if type(data)==str: data=data.encode('utf-8')
                self._write_file(handle, data) # type: ignore
        except OSError: pass
    def _close_stdin_fd(self):
        # Closing an already-closed handle may close an unrelated handle that reused its value
        with self._stdin_close_lock:
            if not self.stdin_closed:
                self.stdin_closed=True
                kernel32.CloseHandle(self.stdin_fd)
    def _update_window_size(self):
        # Use the size of the console window (os.get_terminal_size), not the screen buffer size,
        # which includes the scrollback (e.g. 9001 lines in a console window)
        if self.console_handle==None: return
        try:
            size=os.get_terminal_size()
            new_size=(size.columns, size.lines)
            if new_size!=self.last_terminal_size:
                self.last_terminal_size=new_size
                w_assert(kernel32.ResizePseudoConsole(self.console_handle, COORD(*new_size))==S_OK, "ResizePseudoConsole failed")
        except OSError: pass
    def read_stdin(self) -> bytes:
        stdin_handle=self._get_std_handles()[0]
        if _is_console(stdin_handle):
            events_read = wintypes.DWORD()
            input_records = INPUT_RECORD_arr()
            arr_size=input_records._length_
            w_assert(kernel32.ReadConsoleInputW(stdin_handle, ctypes.byref(input_records), arr_size, ctypes.byref(events_read)))
            chars=self._pending_surrogate
            for x in range(events_read.value):
                record=input_records[x]
                if record.EventType==KEY_EVENT:
                    key_event=record.Event.KeyEvent
                    if key_event.bKeyDown:
                        chars+=key_event.uChar.UnicodeChar*key_event.wRepeatCount
                elif record.EventType==WINDOW_BUFFER_SIZE_EVENT:
                    self._update_window_size()
            # Characters outside of the BMP (e.g. emoji) are received as two UTF-16 surrogates, which can't be encoded separately
            # Keep an incomplete surrogate pair for the next read, and combine the pairs
            if len(chars)>0 and '\ud800'<=chars[-1]<='\udbff':
                self._pending_surrogate=chars[-1]
                chars=chars[:-1]
            else: self._pending_surrogate=''
            total_data=chars.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace').encode('utf-8')
            if len(total_data)>0:
                # Initial sequences must be the position response or \x1b[I
                if re.fullmatch(rb"\x1b\[(\d+;\d+R|I)", total_data)==None:
                    self.init_in_seq_left=0
                # Process initial input sequences
                if self.init_in_seq_left>0:
                    self.write_pty(total_data)
                    self.init_in_seq_left-=1
                    return b''
            return total_data
        else: # Pipes and files
            return self._read_data(stdin_handle)
    def write_output(self, data: bytes, is_stderr: bool=False):
        if is_stderr: raise NotImplementedError
        self._write_data(self._get_std_handles()[1], data)
    def read_pty(self, is_stderr: bool=False) -> bytes:
        if is_stderr: raise NotImplementedError
        data=self._read_data(self.stdout_fd)
        
        self.ends_with_R=data.endswith(b'\r')
        if len(data)>0:
            # If initial sequences doesn't start with ESC, always assume process output
            if not data.startswith(b'\x1b'): self.init_out_seq_left=0
            # Handle initial control sequences: Write directly to output
            if self.init_out_seq_left>0:
                self.write_output(data)
                self.init_out_seq_left-=1
                return b''
        return data
    def write_pty(self, data: bytes):
        self._write_data(self.stdin_fd, data)
    def get_readable_descriptors(self, timeout: float) -> set:
        # Possible values: ["stdin", "stdout", "stderr"]
        def read_available(handle: wintypes.HANDLE) -> bool:
            try:
                input_available=wintypes.DWORD()
                if _is_console(handle):
                    w_assert(kernel32.GetNumberOfConsoleInputEvents(handle, ctypes.byref(input_available)))
                elif kernel32.GetFileType(handle)==FILE_TYPE_PIPE:
                    w_assert(kernel32.PeekNamedPipe(
                        handle, None, 0, None,
                        ctypes.byref(input_available), # Get available bytes
                        None # lpBytesLeftThisMessage
                    ))
                else: return True # e.g. files are always readable
                return input_available.value>0
            except OSError: return False
        # Check for window size changes
        self._update_window_size()
        avail_handles=set()
        init_time=time.perf_counter()
        counter=0
        while counter==0 or time.perf_counter()-init_time<timeout:
            counter+=1

            stdin_handle=self._get_std_handles()[0]
            # Check stdin
            if not self.input_is_pipe and read_available(stdin_handle):
                avail_handles.add("stdin")
            # Check stdout
            if read_available(self.stdout_fd):
                avail_handles.add("stdout")
            if len(avail_handles)>0: break
            time.sleep(0.001)
        return avail_handles
    def get_term_attrs(self, make_raw=False) -> Optional[Any]:
        try:
            stdin_handle, stdout_handle=self._get_std_handles()
            input_mode=wintypes.DWORD()
            w_assert(kernel32.GetConsoleMode(stdin_handle, ctypes.byref(input_mode)))
            output_mode=wintypes.DWORD()
            w_assert(kernel32.GetConsoleMode(stdout_handle, ctypes.byref(output_mode)))
            if make_raw:
                input_mode.value &= ~(ENABLE_ECHO_INPUT | ENABLE_LINE_INPUT | ENABLE_PROCESSED_INPUT)
                input_mode.value |= ENABLE_VIRTUAL_TERMINAL_INPUT
                output_mode.value |= ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING
            return [input_mode.value, output_mode.value]
        except OSError: return None
    def set_host_term_attrs(self, term_attrs):
        try:
            stdin_handle, stdout_handle=self._get_std_handles()
            w_assert(kernel32.SetConsoleMode(stdin_handle, term_attrs[0]))
            w_assert(kernel32.SetConsoleMode(stdout_handle, term_attrs[1]))
        except OSError: return None
    def get_foreground_pid(self) -> Optional[int]:
        # Not applicable for Windows processes
        return None
    def get_proc_status(self) -> Optional[int]:
        # Returns None if running; returns exit code if finished
        # Check whether the process has exited first: it might exit with code 259 (STILL_ACTIVE)
        wait_result=kernel32.WaitForSingleObject(self.process_handle, 0)
        w_assert(wait_result!=0xFFFFFFFF) # WAIT_FAILED
        if wait_result!=WAIT_OBJECT_0: return None
        exit_code=wintypes.DWORD()
        w_assert(kernel32.GetExitCodeProcess(self.process_handle, ctypes.byref(exit_code)))
        return exit_code.value
    def _reset_output(self):
        if self.ends_with_R: self.write_output(b'\n')
        if _is_console(self._get_std_handles()[1]):
            # Unset UTF-8 extended edit mode to prevent issues with some apps
            self.write_output(b'\x1b[?9001l') 
            # Reset color
            self.write_output(b'\x1b[0m')
    def reset_terminal(self):
        if self.prev_attrs!=None: self.set_host_term_attrs(self.prev_attrs) # restore previous attributes
        if _is_console(self._get_std_handles()[1]):
            self.write_output(b"\x1b[0m\x1b[?1;1000;1001;1002;1003;1005;1006;1015;1016l\r\n\x1b[J") # reset color, mouse reporting, and clear the rest of the screen
        self._reset_output()
    def handle_exit(self) -> int:
        self._reset_output()
        # Absorb any remaining standard input to avoid spurious characters
        if "stdin" in self.get_readable_descriptors(timeout=0.01):
            self.read_stdin()
        # Close handles when done
        self._close_stdin_fd() # Might have already closed in pipe_forward loop
        w_assert(kernel32.CloseHandle(self.stdout_fd))
        if self.console_handle!=None:
            kernel32.ClosePseudoConsole(self.console_handle)
        # Restore console mode
        if self.prev_attrs!=None:
            self.set_host_term_attrs(self.prev_attrs)
        # Return exit code
        exit_code=self.get_proc_status()
        return exit_code if exit_code!=None else 0
