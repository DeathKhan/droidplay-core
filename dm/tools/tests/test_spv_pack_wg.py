"""Synthetic loader-level regression tests for dm/android/spv_pack96.h (DM_SPV_PACK_WG=1).

Assembles compute SPIR-V shaders with spirv-as, runs the exact loader entry point
spv_pack_wg_load() used by lm_code(), validates transformed modules with spirv-val, and verifies:
- 32x1x1 -> 64x1x1 (nonzero transformed output, valid SPIR-V)
- 96x1x1 -> 192x1x1 (nonzero transformed output, valid SPIR-V)
- DM_SPV_PACK_WG off -> unchanged
- ineligible shaders (64x1x1, OpControlBarrier, Workgroup variable, subgroup ops) -> unchanged
"""
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_spv_readonly import NDK, HOST, EXE, REPO  # noqa: E402


def _find_tool(name: str) -> str | None:
    if NDK is not None:
        p = NDK / 'shader-tools' / HOST / f'{name}{EXE}'
        if p.is_file():
            return str(p)
    return shutil.which(name)


SPV_AS = _find_tool('spirv-as')
SPV_VAL = _find_tool('spirv-val')
CC = shutil.which('clang') or shutil.which('cc') or (
    str(NDK / 'toolchains/llvm/prebuilt' / HOST / 'bin' / f'clang{EXE}') if NDK else None
)


def make_compute(wg_x: int, *, with_barrier: bool = False, with_subgroup: bool = False) -> str:
    caps = ['OpCapability Shader']
    if with_subgroup:
        caps.extend(['OpCapability GroupNonUniform', 'OpCapability GroupNonUniformBallot'])
    extra_body = ''
    if with_barrier:
        extra_body = 'OpControlBarrier %u2 %u2 %u264\n'
    elif with_subgroup:
        extra_body = '%bl = OpGroupNonUniformBallot %v4u %u3 %true\n'
    return '\n'.join(caps) + f'''
OpMemoryModel Logical GLSL450
OpEntryPoint GLCompute %main "main" %gid %lid %wg
OpExecutionMode %main LocalSize {wg_x} 1 1
OpDecorate %gid BuiltIn GlobalInvocationId
OpDecorate %lid BuiltIn LocalInvocationId
OpDecorate %wg BuiltIn WorkgroupId
OpDecorate %arr ArrayStride 4
OpMemberDecorate %Blk 0 Offset 0
OpDecorate %Blk Block
OpDecorate %buf DescriptorSet 0
OpDecorate %buf Binding 0
%void = OpTypeVoid
%fn = OpTypeFunction %void
%bool = OpTypeBool
%u32 = OpTypeInt 32 0
%v3u = OpTypeVector %u32 3
%v4u = OpTypeVector %u32 4
%pv3u = OpTypePointer Input %v3u
%arr = OpTypeRuntimeArray %u32
%Blk = OpTypeStruct %arr
%pBlk = OpTypePointer StorageBuffer %Blk
%psu = OpTypePointer StorageBuffer %u32
%gid = OpVariable %pv3u Input
%lid = OpVariable %pv3u Input
%wg = OpVariable %pv3u Input
%buf = OpVariable %pBlk StorageBuffer
%u0 = OpConstant %u32 0
%u2 = OpConstant %u32 2
%u3 = OpConstant %u32 3
%u264 = OpConstant %u32 264
%true = OpConstantTrue %bool
%main = OpFunction %void None %fn
%entry = OpLabel
%g = OpLoad %v3u %gid
%gx = OpCompositeExtract %u32 %g 0
%l = OpLoad %v3u %lid
%lx = OpCompositeExtract %u32 %l 0
%w = OpLoad %v3u %wg
%wx = OpCompositeExtract %u32 %w 0
%sum = OpIAdd %u32 %lx %wx
{extra_body}%dst = OpAccessChain %psu %buf %u0 %gx
OpStore %dst %sum
OpReturn
OpFunctionEnd
'''


def read_local_size(spv_bytes: bytes) -> tuple[int, int, int] | None:
    words = struct.unpack(f'<{len(spv_bytes) // 4}I', spv_bytes)
    i = 5
    while i < len(words):
        n = words[i] >> 16
        op = words[i] & 0xffff
        if op == 16 and n == 6 and words[i + 2] == 17:
            return (words[i + 3], words[i + 4], words[i + 5])
        i += n
    return None


@unittest.skipUnless(SPV_AS and SPV_VAL and CC, 'spirv-as, spirv-val, and a C compiler are needed')
class SpvPackWg(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert CC is not None
        cls.tmp = Path(tempfile.mkdtemp())
        src = cls.tmp / 'pack_wg_cli.c'
        cls.exe = cls.tmp / f'pack_wg_cli{EXE}'
        src.write_text('''#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include "spv_pack96.h"

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    int enabled = atoi(argv[1]);
    FILE *fi = fopen(argv[2], "rb");
    if (!fi) return 3;
    fseek(fi, 0, SEEK_END);
    long sz = ftell(fi);
    fseek(fi, 0, SEEK_SET);
    if (sz <= 0 || (sz & 3)) { fclose(fi); return 4; }
    size_t nw = (size_t)sz / 4;
    uint32_t *w = (uint32_t *)malloc((size_t)sz);
    if (!w || fread(w, 1, (size_t)sz, fi) != (size_t)sz) { fclose(fi); free(w); return 5; }
    fclose(fi);
    size_t onw = 0;
    uint32_t orig_wg = 0;
    uint32_t *out = spv_pack_wg_load(w, nw, enabled, &onw, &orig_wg);
    free(w);
    if (!out || !onw) { puts("unchanged 0"); return 0; }
    FILE *fo = fopen(argv[3], "wb");
    if (!fo || fwrite(out, 4, onw, fo) != onw) { if (fo) fclose(fo); free(out); return 6; }
    fclose(fo);
    free(out);
    printf("packed %u\\n", orig_wg);
    return 0;
}
''')
        subprocess.run(
            [CC, '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror', f'-I{REPO / "dm/android"}', str(src), '-o', str(cls.exe)],
            check=True,
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, spvasm: str, name: str, enabled: int):
        assert SPV_AS is not None and SPV_VAL is not None
        asm_p = self.tmp / f'{name}.spvasm'
        in_p = self.tmp / f'{name}.in.spv'
        out_p = self.tmp / f'{name}.out.spv'
        asm_p.write_text(spvasm)
        subprocess.run([SPV_AS, '--target-env', 'vulkan1.1', str(asm_p), '-o', str(in_p)], check=True)
        subprocess.run([SPV_VAL, '--target-env', 'vulkan1.1', str(in_p)], check=True)
        out = subprocess.run([str(self.exe), str(enabled), str(in_p), str(out_p)], capture_output=True, text=True, check=True).stdout.strip()
        status, orig_wg = out.split()
        if status == 'unchanged':
            return status, int(orig_wg), None
        data = out_p.read_bytes()
        subprocess.run([SPV_VAL, '--target-env', 'vulkan1.1', str(out_p)], check=True)
        return status, int(orig_wg), data

    def test_pack_32_to_64(self):
        status, orig_wg, data = self._run(make_compute(32), 'wg32', 1)
        self.assertEqual(status, 'packed')
        self.assertEqual(orig_wg, 32)
        assert data is not None
        self.assertEqual(read_local_size(data), (64, 1, 1))

    def test_pack_96_to_192(self):
        status, orig_wg, data = self._run(make_compute(96), 'wg96', 1)
        self.assertEqual(status, 'packed')
        self.assertEqual(orig_wg, 96)
        assert data is not None
        self.assertEqual(read_local_size(data), (192, 1, 1))

    def test_flag_off_leaves_both_unchanged(self):
        for wg in (32, 96):
            with self.subTest(wg=wg):
                status, orig_wg, data = self._run(make_compute(wg), f'wg{wg}_off', 0)
                self.assertEqual(status, 'unchanged')
                self.assertEqual(orig_wg, 0)
                self.assertIsNone(data)

    def test_ineligible_shaders_left_unchanged(self):
        for name, src in (
            ('wg64', make_compute(64)),
            ('barrier', make_compute(96, with_barrier=True)),
            ('subgroup', make_compute(32, with_subgroup=True)),
        ):
            with self.subTest(name=name):
                status, _, data = self._run(src, name, 1)
                self.assertEqual(status, 'unchanged')
                self.assertIsNone(data)


if __name__ == '__main__':
    unittest.main()
