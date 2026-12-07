"""Win32 Job Object: assign a suspended child before its first instruction.

Requires Windows 10+; nested jobs are supported. Refuse execution when
the inherited job or host policy disallows assignment.
"""
import ctypes as C
from ctypes import wintypes as W


class BasicLimits(C.Structure):
    _fields_ = [('PerProcessUserTimeLimit', C.c_longlong), ('PerJobUserTimeLimit', C.c_longlong),
                ('LimitFlags', W.DWORD), ('MinimumWorkingSetSize', C.c_size_t),
                ('MaximumWorkingSetSize', C.c_size_t), ('ActiveProcessLimit', W.DWORD),
                ('Affinity', C.c_size_t), ('PriorityClass', W.DWORD), ('SchedulingClass', W.DWORD)]


class IOCounters(C.Structure):
    _fields_ = [(name,C.c_ulonglong) for name in ('ReadOperationCount','WriteOperationCount',
                'OtherOperationCount','ReadTransferCount','WriteTransferCount','OtherTransferCount')]


class ExtendedLimits(C.Structure):
    _fields_ = [('BasicLimitInformation', BasicLimits), ('IoInfo', IOCounters),
                ('ProcessMemoryLimit', C.c_size_t), ('JobMemoryLimit', C.c_size_t),
                ('PeakProcessMemoryUsed', C.c_size_t), ('PeakJobMemoryUsed', C.c_size_t)]


class ThreadEntry(C.Structure):
    _fields_ = [('dwSize',W.DWORD), ('cntUsage',W.DWORD), ('th32ThreadID',W.DWORD),
                ('th32OwnerProcessID',W.DWORD), ('tpBasePri',W.LONG), ('tpDeltaPri',W.LONG),
                ('dwFlags',W.DWORD)]


def api(name, restype, *argtypes):
    fn = getattr(C.WinDLL('kernel32', use_last_error=True), name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


close_handle = api('CloseHandle',W.BOOL,W.HANDLE)
create_job = api('CreateJobObjectW',W.HANDLE,C.c_void_p,W.LPCWSTR)
set_job = api('SetInformationJobObject',W.BOOL,W.HANDLE,C.c_int,C.c_void_p,W.DWORD)
assign = api('AssignProcessToJobObject',W.BOOL,W.HANDLE,W.HANDLE)
terminate_job = api('TerminateJobObject',W.BOOL,W.HANDLE,W.UINT)
open_process = api('OpenProcess',W.HANDLE,W.DWORD,W.BOOL,W.DWORD)
snapshot = api('CreateToolhelp32Snapshot',W.HANDLE,W.DWORD,W.DWORD)
first = api('Thread32First',W.BOOL,W.HANDLE,C.POINTER(ThreadEntry))
next_thread = api('Thread32Next',W.BOOL,W.HANDLE,C.POINTER(ThreadEntry))
open_thread = api('OpenThread',W.HANDLE,W.DWORD,W.BOOL,W.DWORD)
resume = api('ResumeThread',W.DWORD,W.HANDLE)


def require(ok):
    if not ok:
        raise C.WinError(C.get_last_error())


class WindowsJob:
    def __init__(self, policy):
        self.handle = create_job(None,None)
        require(self.handle)
        try:
            data = ExtendedLimits()
            basic = data.BasicLimitInformation
            # process/job time, active processes, process/job memory, kill-on-close.
            basic.LimitFlags = 0x2 | 0x4 | 0x8 | 0x100 | 0x200 | 0x2000
            basic.PerProcessUserTimeLimit = policy.cpu_seconds * 10_000_000
            basic.PerJobUserTimeLimit = policy.job_cpu_seconds * 10_000_000
            basic.ActiveProcessLimit = policy.processes
            data.ProcessMemoryLimit = policy.memory
            data.JobMemoryLimit = policy.job_memory
            require(set_job(self.handle,9,C.byref(data),C.sizeof(data)))
        except BaseException:
            self.close()
            raise

    def attach_and_resume(self, pid):
        process = open_process(0x0001 | 0x0100,False,pid)  # TERMINATE | SET_QUOTA
        require(process)
        try:
            require(assign(self.handle,process))
        finally:
            close_handle(process)
        snap = snapshot(0x00000004,0)  # TH32CS_SNAPTHREAD
        if not snap or snap == C.c_void_p(-1).value:
            raise C.WinError(C.get_last_error())
        try:
            entry = ThreadEntry()
            entry.dwSize = C.sizeof(entry)
            require(first(snap,C.byref(entry)))
            threads = []
            while True:
                if entry.th32OwnerProcessID == pid:
                    threads.append(entry.th32ThreadID)
                entry.dwSize = C.sizeof(entry)
                if not next_thread(snap,C.byref(entry)):
                    if C.get_last_error()!=18:  # ERROR_NO_MORE_FILES
                        raise C.WinError(C.get_last_error())
                    break
            if len(threads)!=1:
                raise OSError('У приостановленного Git должен быть один поток')
            thread = open_thread(0x0002,False,threads[0])
            require(thread)
            try:
                if resume(thread)!=1:
                    raise OSError('Не удалось запустить ограниченный Git')
            finally:
                close_handle(thread)
        finally:
            close_handle(snap)

    def terminate(self):
        if self.handle:
            require(terminate_job(self.handle,1))

    def close(self):
        if self.handle:
            close_handle(self.handle)
            self.handle = None
