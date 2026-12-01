// The size a work VM job or a test run got and why (ADR-390, 13-work-vm.md section 2.1): the optional `resources` of
// the `workvm.run` and `test.run` bodies and of the `test.run` result checked against `workvm_resources` of the
// contracts, and the line the chat shows for it.
import { describe, expect, it } from 'vitest';
import { resources } from '../../../src/core/chat/shape';
import { parseTestRun, parseTestRunResult } from '../../../src/core/chat/testrun';
import { parseWorkvmRun, parseWorkvmState, resourcesText } from '../../../src/core/chat/workvm';

const declared = { cpus: 8, memory_mib: 16384, disk_gib: null, sources: ['ci.sh:2'] };
const valid = {
  declared,
  size: 'large',
  reason: 'declared',
  message: 'Resource declaration ci.sh:2: cpus=8 memory=16GiB - large 8 CPU / 16 GiB.',
};

describe('workvm_resources', () => {
  it('accepts the contract shapes', () => {
    expect(resources(valid)).toBe(true);
    expect(resources({ ...valid, declared: null, size: 'standard', reason: 'not_declared' })).toBe(true);
    expect(resources({ ...valid, declared: { ...declared, disk_gib: 100, sources: ['Prüfung.sh:1'] } })).toBe(true);
  });

  it.each([
    ['an unknown reason', { ...valid, reason: 'default' }],
    ['an unknown size', { ...valid, size: 'huge' }],
    ['a message that is not ASCII', { ...valid, message: 'Prüfung' }],
    ['an empty message', { ...valid, message: '' }],
    ['an extra field', { ...valid, gpus: 1 }],
    ['no cpus', { ...valid, declared: { ...declared, cpus: 0 } }],
    ['a source without its line', { ...valid, declared: { ...declared, sources: ['ci.sh'] } }],
    ['a source with a control character', { ...valid, declared: { ...declared, sources: ['a\nb:1'] } }],
    ['a source that is too long', { ...valid, declared: { ...declared, sources: [`${'a'.repeat(4200)}:1`] } }],
    ['no source', { ...valid, declared: { ...declared, sources: [] } }],
    ['sources that are no list', { ...valid, declared: { ...declared, sources: 'ci.sh:2' } }],
    ['a declared need that is no object', { ...valid, declared: 8 }],
  ])('refuses %s', (_name, value) => {
    expect(resources(value)).toBe(false);
  });

  it('is optional in the bodies and the result', () => {
    const run = {
      workvm_id: 'wvm-0123abcd',
      job_id: 'j-0123456789ab',
      kind: 'exec',
      command: 'bash ci.sh',
      state: 'exited',
      exit_code: 0,
      started_at: '2026-11-21T12:00:00.000Z',
      ended_at: '2026-11-21T12:00:02.500Z',
      duration_ms: 2500,
      output: 'ok\n',
      output_bytes: 3,
    };
    expect(parseWorkvmRun({ ...run, resources: valid })).not.toBeNull();
    expect(parseWorkvmRun({ ...run, resources: { ...valid, reason: 'x' } })).toBeNull();
    const result = {
      run_id: 'tr-0123456789ab',
      state: 'passed',
      exit_code: 0,
      duration_ms: 1,
      ready_ms: 1,
      summary: null,
      log: null,
      tail: '',
      reason: null,
    };
    expect(parseTestRunResult({ ...result, resources: valid })).not.toBeNull();
    const body = {
      ...result,
      operation_id: '0190f000-0000-7000-8000-00000000c009',
      kind: 'unit',
      command: 'pytest',
      cwd: '/workspace',
      size: 'large',
      started_at: '2026-11-21T12:00:00.000Z',
      ended_at: null,
    };
    expect(parseTestRun({ ...body, resources: valid })).not.toBeNull();
    expect(parseTestRun({ ...body, resources: null })).toBeNull();
  });

  it('knows the reason resized of a deleted VM', () => {
    const state = {
      workvm_id: 'wvm-0123abcd',
      state: 'deleted',
      scope: 'task',
      size: 'standard',
      cpus: 4,
      memory_mib: 8192,
      disk_gib: 50,
      implicit: true,
      reason: 'resized',
      started_at: '2026-11-21T12:00:00.000Z',
      ended_at: '2026-11-21T12:01:00.000Z',
      runtime_ms: 60_000,
    };
    expect(parseWorkvmState(state)).not.toBeNull();
  });
});

describe('resourcesText', () => {
  it('names the size without a declaration', () => {
    expect(resourcesText({ ...valid, declared: null, size: 'standard', reason: 'not_declared' } as never)).toEqual({
      key: 'workvm.resources.not_declared',
      size: 'standard',
      cpus: 4,
      memory: '8',
      need: null,
    });
  });

  it('names the declaration, also of a VM that was enlarged', () => {
    expect(resourcesText(valid as never)).toEqual({
      key: 'workvm.resources.declared',
      size: 'large',
      cpus: 8,
      memory: '16',
      need: { sources: 'ci.sh:2', cpus: 8, memory: '16', disk: null },
    });
    const enlarged = {
      ...valid,
      size: 'xlarge',
      reason: 'enlarged',
      declared: { cpus: 2, memory_mib: 1536, disk_gib: 150, sources: ['a:1', 'b:2'] },
    };
    expect(resourcesText(enlarged as never)).toEqual({
      key: 'workvm.resources.enlarged',
      size: 'xlarge',
      cpus: 16,
      memory: '32',
      need: { sources: 'a:1, b:2', cpus: 2, memory: '1.5', disk: 150 },
    });
  });
});
