/** Guard documentation deployment triggers, validation gates, permissions, and action pins. */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { parse } from 'yaml';
import { repoRoot } from '../../src/lib/paths.mjs';

/**
 * Read a repository workflow using YAML 1.2 so `on` remains a string key.
 * @param {string} filename Workflow filename within .github/workflows.
 * @returns {ReturnType<typeof parse>} Parsed workflow definition.
 */
function readWorkflow(filename) {
  return parse(
    readFileSync(resolve(repoRoot(), '.github/workflows', filename), 'utf8'),
    { version: '1.2' },
  );
}

/**
 * Evaluate only the main-branch equality supported by the deployment guard.
 * @param {unknown} condition Workflow job condition.
 * @param {string} ref GitHub ref being evaluated.
 * @returns {boolean} Whether the ref satisfies the condition.
 * @throws {Error} If the condition is not exactly a main-branch equality.
 */
function evaluateDeployCondition(condition, ref) {
  const match = typeof condition === 'string'
    ? /^\s*github\.ref\s*==\s*(['"])(refs\/heads\/main)\1\s*$/u.exec(condition)
    : null;

  if (!match) {
    throw new Error(`Unsupported deployment condition: ${String(condition)}`);
  }

  return ref === match[2];
}

const deployWorkflow = readWorkflow('docs-site-deploy.yml');
const checkWorkflow = readWorkflow('docs-site.yml');

describe('documentation deployment workflow', () => {
  it('triggers only on pushes to main and manual dispatch', () => {
    expect(Object.keys(deployWorkflow.on).sort()).toEqual([
      'push',
      'workflow_dispatch',
    ]);
    expect(Object.keys(deployWorkflow.on.push).sort()).toEqual([
      'branches',
      'paths',
    ]);
    expect(deployWorkflow.on.push.branches).toEqual(['main']);
  });

  it('requires the build and permits deployment only from main', () => {
    const deploy = deployWorkflow.jobs.deploy;

    expect(deploy.needs).toBe('build');
    expect(evaluateDeployCondition(deploy.if, 'refs/heads/main')).toBe(true);
    expect(
      evaluateDeployCondition(deploy.if, 'refs/heads/feature/docs'),
    ).toBe(false);
  });

  it('checks the lockfile, installs, builds, and checks output before uploading Pages', () => {
    /** @type {Array<{ run?: string, uses?: string }>} */
    const steps = deployWorkflow.jobs.build.steps;
    const lockfile = steps.findIndex((step) => step.run === 'npm run check:lockfile');
    const install = steps.findIndex((step) => step.run === 'npm ci');
    const build = steps.findIndex((step) => step.run === 'npm run build');
    const dist = steps.findIndex((step) => step.run === 'npm run check:dist');
    const upload = steps.findIndex(
      (step) => step.uses?.startsWith('actions/upload-pages-artifact@'),
    );

    expect(lockfile).toBeGreaterThanOrEqual(0);
    expect(install).toBeGreaterThan(lockfile);
    expect(build).toBeGreaterThan(install);
    expect(dist).toBeGreaterThan(build);
    expect(upload).toBeGreaterThan(dist);
  });

  it('does not allow jobs or steps to bypass failed checks', () => {
    for (const [name, job] of Object.entries(deployWorkflow.jobs)) {
      for (const node of [job, ...(job.steps ?? [])]) {
        expect(node['continue-on-error'], name).toBeUndefined();
        expect(String(node.if ?? ''), name).not.toMatch(
          /\b(?:always|failure)\s*\(/iu,
        );
      }
    }
  });

  it('grants Pages and identity-token writes only to deployment', () => {
    expect(deployWorkflow.permissions).toEqual({});
    expect(deployWorkflow.jobs.build.permissions).toEqual({
      contents: 'read',
    });
    expect(deployWorkflow.jobs.deploy.permissions).toEqual({
      pages: 'write',
      'id-token': 'write',
    });

    for (const [name, job] of Object.entries(deployWorkflow.jobs)) {
      if (name !== 'deploy') {
        expect(job.permissions, name).not.toBe('write-all');
        expect(job.permissions?.pages, name).not.toBe('write');
        expect(job.permissions?.['id-token'], name).not.toBe('write');
      }
    }
  });

  it('pins every action and reusable workflow to a 40-character commit SHA', () => {
    for (const [name, job] of Object.entries(deployWorkflow.jobs)) {
      for (const node of [job, ...(job.steps ?? [])]) {
        if ('uses' in node) {
          expect(node.uses, name).toMatch(/^[^@\s]+@[0-9a-f]{40}$/iu);
        }
      }
    }
  });

  it('checks deployment workflow changes and covers every checked push path', () => {
    const deploymentPath = '.github/workflows/docs-site-deploy.yml';

    expect(checkWorkflow.on.pull_request.paths).toContain(deploymentPath);
    expect(checkWorkflow.on.push.paths).toContain(deploymentPath);
    expect(deployWorkflow.on.push.paths).toEqual(
      expect.arrayContaining(checkWorkflow.on.push.paths),
    );
  });
});
