# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise query-only LaunchServices compatibility without guest firmware."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


def function(source, signature):
    start = source.index(signature)
    end = source.index('{', start) + 1
    depth = 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


class LaunchServicesProfile(unittest.TestCase):
    @unittest.skipUnless(shutil.which('c++'), 'requires a C++ compiler')
    def test_query_scope_and_internal_applied_profile(self):
        source = (ROOT / 'kernel/proc.cpp').read_text()
        query = function(source, 'bool sandboxed(int32_t pid, bool profile_query)')
        program = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>
bool phone;
int held;
namespace identity { bool phone() { return ::phone; } }
namespace shm {
struct Hold { explicit Hold(int&) { assert(!held); ++held; } ~Hold() { --held; } };
}
struct Proc { int pid; const char* path; bool sandboxed; } caller, target;
struct { int lock; } table, *g = &table;
Proc& self() { return caller; }
Proc* by_pid(int32_t pid) { assert(held == 1); return pid == 123 ? &target : nullptr; }
''' + query + r'''
int main() {
  int cases = 0;
  for (bool ios : {false, true})
    for (bool applied : {false, true})
      for (int caller_pid : {123, 456})
        for (const char* inspector : {"/usr/libexec/lsd", "/usr/libexec/pkd",
                                     "/usr/libexec/locationd", "/tmp/lsd", "/tmp/pkd"})
          for (const char* subject : {"/usr/libexec/pkd", "/usr/libexec/locationd", "/tmp/pkd",
                                     "/Applications/Example.app/pkd", "/usr/libexec/other"}) {
            phone = ios;
            caller = {caller_pid, inspector, true};
            target = {123, subject, applied};
            bool ls_client = !strcmp(inspector, "/usr/libexec/lsd") &&
                (!strcmp(subject, "/usr/libexec/pkd") || !strcmp(subject, "/usr/libexec/locationd"));
            bool pkd_self = caller_pid == 123 && !strcmp(subject, "/usr/libexec/pkd");
            for (bool query : {false, true}) {
              bool store = ios && query && (ls_client || pkd_self);
              assert(sandboxed(123, query) == (applied && !store));
              assert(!sandboxed(999, query));
              assert(!held);
              ++cases;
            }
          }
  printf("LaunchServices profile: %d combinations and missing-PID controls OK\n", cases);
}
'''
        with tempfile.TemporaryDirectory() as temporary:
            cpp, binary = Path(temporary) / 'test.cpp', Path(temporary) / 'test'
            cpp.write_text(program)
            subprocess.run(['c++', '-std=c++20', '-Wall', '-Wextra', '-Werror',
                            str(cpp), '-o', str(binary)], check=True, timeout=30)
            subprocess.run([str(binary)], check=True, timeout=10)

    def test_only_no_operation_syscall_opts_into_query_compatibility(self):
        header = (ROOT / 'kernel/proc.h').read_text()
        self.assertIn('bool sandboxed(int32_t pid, bool profile_query = false);', header)
        sandbox = (ROOT / 'kernel/sandbox.cpp').read_text()
        self.assertIn('proc::sandboxed(proc::self_pid()) && profile_vault(host_path, fd)', sandbox)
        opt_ins = [file.name for file in (ROOT / 'kernel').glob('*.cpp')
                   if re.search(r'proc::sandboxed\([^;\n]*,\s*true\)', file.read_text())]
        self.assertEqual(opt_ins, ['bsd.cpp'])
        bsd = (ROOT / 'kernel/bsd.cpp').read_text()
        self.assertIn('if (!args[2]) {\n          result = proc::sandboxed(target_pid, true) ? 1 : 0;', bsd)


if __name__ == '__main__':
    unittest.main()
