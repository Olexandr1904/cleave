// The "New Project" wizard's model (dashboard/static/js/project-wizard-model.js): its steps, the payload, the
// errors sorted to their steps, the draft screen's groups, the restart's outcome.
// Run: node --test tests/js/*.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';

const W = await import('../../dashboard/static/js/project-wizard-model.js');

const HOSTILE = ['<script>alert(1)</script>', '"><img src=x onerror=alert(1)>'];

const ids = steps => steps.map(s => s.id);

function newProjectForm() {
  const form = W.emptyForm();
  Object.assign(form.identity, { project_id: 'acme', display_name: 'Acme', repo_id: 'app', repo_display_name: 'App' });
  Object.assign(form.tracker.jira, { url: 'https://tracker.example.com', project_key: 'ACME', email: 'bot@example.com',
    token: 'jira-secret-1', trigger_labels: ['ai-pipeline'] });
  Object.assign(form.vcs, { default_branch: 'main', tracker_label: 'app', token: 'forge-secret-1' });
  Object.assign(form.vcs.github, { owner: 'acme', repo: 'app' });
  Object.assign(form.telegram, { chat_id: '-100', language: 'en' });
  return form;
}

function addRepoForm() {
  const form = newProjectForm();
  form.mode = 'add_repo';
  form.identity.repo_id = 'web';
  form.vcs.tracker_label = 'web';
  return form;
}

function setup(over = {}) {
  return {
    project_id: 'acme', repo_id: 'app', mode: 'new_project', state: 'review', error: '', answers: {},
    both_own: false,
    sources: {
      test_all: 'package.json', test_one: '', lint: 'package.json', build: 'Makefile', notes: 'README.md',
      run_app: 'README.md', plans: '', commit: 'CONTRIBUTING.md', owns: 'README.md', base_layer: '',
      required_files: { 'config/local.json': 'README.md', 'app/key.pem': '' },
      build_env: { NPM_TOKEN: '.npmrc' },
      traps: { 'Run the tests serially': 'README.md' },
    },
    open: ['the lint command'],
    fields: {
      bug_types: ['Bug', 'Defect'], test_all: 'npm test', test_one: 'npm test -- <file>', lint: 'npm run lint',
      build: 'make', notes: 'Node 20', required_files: [{ path: 'config/local.json', why: 'local config' },
        { path: 'app/key.pem', why: 'signing' }],
      build_env: ['NPM_TOKEN', 'CI'], bug_branch: 'bugfix/<KEY>-<summary>, kebab case',
      task_branch: 'task/<KEY>-<summary>, kebab case', run_app: 'npm start',
      plans: 'the path the ticket names, then ai_instructions/<KEY>/', commit: 'conventional', owns: 'the web app',
      base_layer: 'None.', traps: ['Run the tests serially'],
    },
    files: [{ path: 'config/local.json', why: 'local config', present: false, uploaded: null },
      { path: 'app/key.pem', why: 'signing', present: true, uploaded: { size: 10, at: '2026-12-08T10:00:00Z' } }],
    variables: [{ name: 'NPM_TOKEN', set: false }, { name: 'CI', set: true }],
    checkout: 'workspaces/acme/app', files_written: [], env_added: [], left_on_host: [],
    draft_cost_usd: 0.1, draft_turns: 3, ...over,
  };
}

const rowsOf = groups => groups.flatMap(g => g.rows);
const row = (groups, key) => rowsOf(groups).find(r => r.key === key);

// The organizations on disk as GET /api/projects/setup lists them: one made before shared forges, one with a shared
// GitLab, one with a shared GitHub, one label-free.
const PROJECTS = [
  { id: 'acme', name: 'Acme', has_chat: true, trigger_labels: ['ai-pipeline'], tracker: 'jira', label_free: false,
    forge: null, repos: [{ id: 'app', provider: 'github', tracker_label: 'app', token_var: 'ACME_GITHUB_TOKEN' }] },
  { id: 'initech', name: 'Initech', has_chat: true, trigger_labels: ['ai-pipeline'], tracker: 'jira', label_free: false,
    forge: { provider: 'gitlab', url: 'https://gitlab.example.com', token_var: 'INITECH_GITLAB_TOKEN' },
    repos: [{ id: 'pos', provider: 'gitlab', tracker_label: 'pos', token_var: '' }] },
  { id: 'globex', name: 'Globex', has_chat: true, trigger_labels: ['ai-pipeline'], tracker: 'jira', label_free: false,
    forge: { provider: 'github', url: '', token_var: 'GLOBEX_GITHUB_TOKEN' }, repos: [] },
  { id: 'quiet', name: 'Quiet', has_chat: true, trigger_labels: [], tracker: 'jira', label_free: true, forge: null,
    repos: [{ id: 'svc', provider: 'github', tracker_label: '', token_var: 'QUIET_GITHUB_TOKEN' }] },
];

// A repo added to `projectId`, as the page chooses the organization: its forge's provider preselected.
function addRepoTo(projectId) {
  const form = addRepoForm();
  form.identity.project_id = projectId;
  form.vcs.provider = W.startingProvider(PROJECTS, projectId, form.vcs.provider);
  return form;
}

test('STEPS: the six steps of the wizard', () => {
  assert.deepEqual(W.STEPS, [{ id: 'project', title: 'Organization' }, { id: 'tracker', title: 'Tracker' },
    { id: 'repo', title: 'Repository' }, { id: 'telegram', title: 'Notifications' }, { id: 'draft', title: 'Draft' },
    { id: 'done', title: 'Done' }]);
});

test('emptyForm: a new project with Cleave\'s two skills and Jira\'s default statuses', () => {
  const form = W.emptyForm();
  assert.equal(form.mode, 'new_project');
  assert.deepEqual(form.skills, { bug_skill: 'cleave:fix-this', task_skill: 'cleave:implement-this' });
  assert.equal(form.tracker.provider, 'jira');
  assert.deepEqual(form.tracker.jira.statuses,
    { todo: 'To Do', in_progress: 'In Progress', in_review: 'In Review', done: 'Done' });
  assert.notEqual(W.emptyForm().identity, form.identity, 'each call gives a form of its own');
});

test('stepsFor: a repo in a project that exists skips the tracker and the notifications', () => {
  assert.deepEqual(ids(W.stepsFor('new_project')), ['project', 'tracker', 'repo', 'telegram', 'draft', 'done']);
  assert.deepEqual(ids(W.stepsFor('add_repo')), ['project', 'repo', 'draft', 'done']);
  assert.equal(W.lastFormStep('new_project'), 'telegram');
  assert.equal(W.lastFormStep('add_repo'), 'repo');
});

test('stepOf: a setup under way opens at Draft, a written one at Done, none at Project', () => {
  for (const state of ['cloning', 'clone_failed', 'drafting', 'draft_failed', 'review']) {
    assert.equal(W.stepOf(setup({ state })), 'draft', state);
  }
  assert.equal(W.stepOf(setup({ state: 'written' })), 'done');
  assert.equal(W.stepOf(null), 'project');
});

test('buildPayload: a new project carries tracker and telegram; an added repo neither', () => {
  const p = W.buildPayload(newProjectForm());
  assert.equal(p.mode, 'new_project');
  assert.deepEqual(p.identity, { project_id: 'acme', display_name: 'Acme', repo_id: 'app', repo_display_name: 'App' });
  assert.equal(p.tracker.provider, 'jira');
  assert.equal(p.tracker.jira.token, 'jira-secret-1');
  assert.deepEqual(p.tracker.jira.trigger_labels, ['ai-pipeline']);
  assert.equal(p.tracker.trello, undefined, 'only the chosen tracker');
  assert.deepEqual(p.vcs, { provider: 'github', github: { owner: 'acme', repo: 'app' }, default_branch: 'main',
    tracker_label: 'app', token: 'forge-secret-1' });
  assert.deepEqual(p.skills, { bug_skill: 'cleave:fix-this', task_skill: 'cleave:implement-this' });
  assert.deepEqual(p.telegram, { chat_id: '-100', language: 'en' }, 'an empty bot token is left out');

  const a = W.buildPayload(addRepoForm());
  assert.equal(a.mode, 'add_repo');
  assert.equal('tracker' in a, false);
  assert.equal('telegram' in a, false);
  assert.deepEqual(a.identity, { project_id: 'acme', repo_id: 'web', repo_display_name: 'App' });
});

test('buildPayload: a borrowed token sends token_from_repo and no token', () => {
  const form = addRepoForm();
  form.vcs.token_from_repo = 'app';
  const p = W.buildPayload(form);
  assert.equal(p.vcs.token_from_repo, 'app');
  assert.equal('token' in p.vcs, false);

  form.vcs.token_from_repo = '';
  const own = W.buildPayload(form);
  assert.equal(own.vcs.token, 'forge-secret-1');
  assert.equal('token_from_repo' in own.vcs, false);

  const fresh = newProjectForm();
  fresh.vcs.token_from_repo = 'app';    // left over from add_repo: a new project has no repo to borrow from
  const np = W.buildPayload(fresh);
  assert.equal(np.vcs.token, 'forge-secret-1');
  assert.equal('token_from_repo' in np.vcs, false);
});

test('buildPayload: an added repo of a shared-forge organization sends its URL and no token', () => {
  const form = addRepoTo('initech');
  Object.assign(form.vcs.gitlab, { url: 'https://other.example.com', project_path: 'team/web' });
  form.vcs.token_from_repo = 'pos';    // left over: the organization's token is used
  assert.deepEqual(W.buildPayload(form, PROJECTS).vcs, { provider: 'gitlab',
    gitlab: { url: 'https://gitlab.example.com', project_path: 'team/web' }, default_branch: 'main',
    tracker_label: 'web' });

  const github = addRepoTo('globex');
  assert.deepEqual(W.buildPayload(github, PROJECTS).vcs, { provider: 'github',
    github: { owner: 'acme', repo: 'app' }, default_branch: 'main', tracker_label: 'web' });
});

test('buildPayload: a repo on another forge than its organization\'s brings its own token, back and forth', () => {
  const form = addRepoTo('initech');                 // the organization shares a GitLab token
  Object.assign(form.vcs.gitlab, { project_path: 'team/web' });
  form.vcs.provider = 'github';
  assert.deepEqual(W.buildPayload(form, PROJECTS).vcs, { provider: 'github',
    github: { owner: 'acme', repo: 'app' }, default_branch: 'main', tracker_label: 'web', token: 'forge-secret-1' });
  form.vcs.provider = 'gitlab';                    // back on the organization's forge: its URL, no token
  assert.deepEqual(W.buildPayload(form, PROJECTS).vcs, { provider: 'gitlab',
    gitlab: { url: 'https://gitlab.example.com', project_path: 'team/web' }, default_branch: 'main',
    tracker_label: 'web' });

  const onGitlab = addRepoTo('globex');            // the organization shares a GitHub token
  onGitlab.vcs.provider = 'gitlab';
  Object.assign(onGitlab.vcs.gitlab, { url: 'https://gitlab.example.com', project_path: 'acme/web' });
  assert.deepEqual(W.buildPayload(onGitlab, PROJECTS).vcs, { provider: 'gitlab',
    gitlab: { url: 'https://gitlab.example.com', project_path: 'acme/web' }, default_branch: 'main',
    tracker_label: 'web', token: 'forge-secret-1' });
});

test('startingProvider: the organization\'s shared forge, else the forge chosen so far', () => {
  assert.equal(W.startingProvider(PROJECTS, 'initech', 'github'), 'gitlab');
  assert.equal(W.startingProvider(PROJECTS, 'globex', 'gitlab'), 'github');
  assert.equal(W.startingProvider(PROJECTS, 'acme', 'gitlab'), 'gitlab', 'no shared forge');
  assert.equal(W.startingProvider(PROJECTS, 'gone', 'github'), 'github');
});

test('withProvider: the forge set, GitLab\'s URL filled with https://gitlab.com when its field is empty', () => {
  const vcs = W.emptyForm().vcs;
  const gitlab = W.withProvider(vcs, 'gitlab');
  assert.equal(gitlab.provider, 'gitlab');
  assert.equal(gitlab.gitlab.url, 'https://gitlab.com');
  assert.equal(vcs.gitlab.url, '', 'the form given is not changed');
  const typed = { ...vcs, gitlab: { url: 'https://gitlab.example.com', project_path: 'a/b' } };
  assert.deepEqual(W.withProvider(typed, 'gitlab').gitlab, { url: 'https://gitlab.example.com', project_path: 'a/b' });
  const github = W.withProvider(vcs, 'github');
  assert.equal(github.provider, 'github');
  assert.equal(github.gitlab.url, '', 'GitHub fills no GitLab URL');
});

test('setProvider: the repo id and name follow the path of the forge now chosen', () => {
  const form = W.emptyForm();
  form.vcs.github.repo = 'sample-app';
  Object.assign(form.identity, W.repoFromPath(form.vcs.github.repo));   // as typed on GitHub
  form.vcs.gitlab.project_path = 'team/Other_App';
  W.setProvider(form, 'gitlab');
  assert.equal(form.vcs.provider, 'gitlab');
  assert.equal(form.vcs.gitlab.url, 'https://gitlab.com', 'as withProvider');
  assert.deepEqual(W.buildPayload(form).identity,
    { project_id: '', display_name: '', repo_id: 'other-app', repo_display_name: 'Other_App' });
  W.setProvider(form, 'github');
  assert.deepEqual([form.identity.repo_id, form.identity.repo_display_name], ['sample-app', 'sample-app']);
  form.vcs.gitlab.project_path = '';
  W.setProvider(form, 'gitlab');
  assert.deepEqual([form.identity.repo_id, form.identity.repo_display_name], ['', ''], 'no path, no repo');
});

test('setProvider: the errors of the repo id and name, which were the other path\'s, go', () => {
  const errors = { 'identity.repo_id': 'Repo id taken', 'identity.repo_display_name': 'Too long',
    'vcs.token': 'Token refused' };
  W.setProvider(W.emptyForm(), 'gitlab', errors);
  assert.deepEqual(errors, { 'vcs.token': 'Token refused' });
  W.setProvider(W.emptyForm(), 'github');     // no errors given: none to drop
});

test('buildPayload: a label-free organization sends no tracker_label', () => {
  const fresh = newProjectForm();
  fresh.tracker.jira.trigger_labels = [];
  const p = W.buildPayload(fresh, PROJECTS);
  assert.deepEqual(p.tracker.jira.trigger_labels, []);
  assert.equal('tracker_label' in p.vcs, false);

  const added = W.buildPayload(addRepoTo('quiet'), PROJECTS);
  assert.equal('tracker_label' in added.vcs, false);
  assert.equal(added.vcs.token, 'forge-secret-1');

  const trello = newProjectForm();
  trello.tracker.provider = 'trello';
  trello.tracker.jira.trigger_labels = [];
  Object.assign(trello.tracker.trello, { trigger_labels: ['ai'] });
  assert.equal(W.buildPayload(trello, PROJECTS).vcs.tracker_label, 'app', 'Trello is never label-free');
  assert.equal(W.buildPayload(addRepoTo('acme'), PROJECTS).vcs.tracker_label, 'web');
});

test('buildPayload: a label-free new organization sends its empty trigger labels, never no key', () => {
  const fresh = newProjectForm();
  fresh.tracker.jira.trigger_labels = [];
  const sent = JSON.parse(JSON.stringify(W.buildPayload(fresh, PROJECTS)));
  assert.ok(Object.hasOwn(sent.tracker.jira, 'trigger_labels'), 'an absent key is refused as required');
  assert.deepEqual(sent.tracker.jira.trigger_labels, []);
});

test('buildPayload: an organization without a shared forge still sends token or token_from_repo', () => {
  const own = W.buildPayload(addRepoTo('acme'), PROJECTS);
  assert.deepEqual(own.vcs, { provider: 'github', github: { owner: 'acme', repo: 'app' }, default_branch: 'main',
    tracker_label: 'web', token: 'forge-secret-1' });

  const form = addRepoTo('acme');
  form.vcs.token_from_repo = 'app';
  const borrowed = W.buildPayload(form, PROJECTS);
  assert.equal(borrowed.vcs.token_from_repo, 'app');
  assert.equal('token' in borrowed.vcs, false);

  const fresh = newProjectForm();
  fresh.identity.project_id = 'initech';    // a new organization has no forge yet, whatever its id
  assert.equal(W.buildPayload(fresh, PROJECTS).vcs.token, 'forge-secret-1');
});

test('sharedForge: the chosen organization\'s forge, only for a repo added to it on that forge', () => {
  const form = addRepoTo('initech');
  const initech = { provider: 'gitlab', url: 'https://gitlab.example.com', token_var: 'INITECH_GITLAB_TOKEN' };
  assert.deepEqual(W.sharedForge(form, PROJECTS), initech);
  form.vcs.provider = 'github';
  assert.equal(W.sharedForge(form, PROJECTS), null, 'a repo on GitHub in a GitLab organization');
  assert.equal(W.sharedForgeLine(form, PROJECTS), '');
  assert.deepEqual(W.vcsCheckToken(form, PROJECTS), { token: 'forge-secret-1' });
  form.vcs.provider = 'gitlab';
  assert.deepEqual(W.sharedForge(form, PROJECTS), initech, 'back on the organization\'s forge');
  assert.deepEqual(W.vcsCheckToken(form, PROJECTS), { token_from: { project_id: 'initech' } });
  assert.equal(W.sharedForge(addRepoTo('acme'), PROJECTS), null);
  assert.equal(W.sharedForge(addRepoTo('gone'), PROJECTS), null);
  assert.equal(W.sharedForge(addRepoTo('initech')), null, 'no organizations listed');
  const fresh = newProjectForm();
  fresh.identity.project_id = 'initech';
  assert.equal(W.sharedForge(fresh, PROJECTS), null);
});

test('sharedForgeLine: the organization, the forge, its variable and its host', () => {
  assert.equal(W.sharedForgeLine(addRepoTo('initech'), PROJECTS),
    'Uses Initech\'s GitLab token (INITECH_GITLAB_TOKEN) at gitlab.example.com.');
  assert.equal(W.sharedForgeLine(addRepoTo('globex'), PROJECTS),
    'Uses Globex\'s GitHub token (GLOBEX_GITHUB_TOKEN) at github.com.');
  assert.equal(W.sharedForgeLine(addRepoTo('acme'), PROJECTS), '');
  const userinfo = structuredClone(PROJECTS);
  userinfo[1].forge.url = 'https://bot:s3cret@GitLab.Example.com:8443/';
  const shown = W.sharedForgeLine(addRepoTo('initech'), userinfo);
  assert.ok(shown.endsWith(' at gitlab.example.com:8443.'), shown);
  assert.ok(!shown.includes('s3cret') && !shown.includes('bot'), shown);
});

test('vcsCheckToken: the three cases', () => {
  assert.deepEqual(W.vcsCheckToken(addRepoTo('acme'), PROJECTS), { token: 'forge-secret-1' });
  const borrowed = addRepoTo('acme');
  borrowed.vcs.token_from_repo = 'app';
  assert.deepEqual(W.vcsCheckToken(borrowed, PROJECTS), { token_from: { project_id: 'acme', repo_id: 'app' } });
  const shared = addRepoTo('initech');
  shared.vcs.token_from_repo = 'pos';    // left over: the organization's token is used
  assert.deepEqual(W.vcsCheckToken(shared, PROJECTS), { token_from: { project_id: 'initech' } });

  const fresh = newProjectForm();
  fresh.vcs.token_from_repo = 'app';    // left over from add_repo
  assert.deepEqual(W.vcsCheckToken(fresh, PROJECTS), { token: 'forge-secret-1' });
});

test('isLabelFree: new and added', () => {
  const fresh = newProjectForm();
  assert.equal(W.isLabelFree(fresh, PROJECTS), false);
  fresh.tracker.jira.trigger_labels = [];
  assert.equal(W.isLabelFree(fresh, PROJECTS), true);
  fresh.tracker.provider = 'trello';
  assert.equal(W.isLabelFree(fresh, PROJECTS), false, 'Trello is never label-free');

  assert.equal(W.isLabelFree(addRepoTo('quiet'), PROJECTS), true);
  assert.equal(W.isLabelFree(addRepoTo('acme'), PROJECTS), false);
  assert.equal(W.isLabelFree(addRepoTo('gone'), PROJECTS), false);
  const emptyJira = addRepoTo('acme');
  emptyJira.tracker.jira.trigger_labels = [];    // the form's tracker is not the added repo's
  assert.equal(W.isLabelFree(emptyJira, PROJECTS), false);
});

test('openRefusal: "+ repo" on an organization the wizard could not read opens no form', () => {
  assert.equal(W.openRefusal(PROJECTS, null, { mode: 'add_repo', projectId: 'my org' }),
    'my org: the wizard cannot read this organization\'s config.');
  assert.equal(W.openRefusal(PROJECTS, null, { mode: 'add_repo', projectId: 'initech' }), '');
  assert.equal(W.openRefusal(PROJECTS, null, { mode: 'new_project' }), '');
  assert.equal(W.openRefusal(PROJECTS, null), '');
  assert.equal(W.openRefusal(PROJECTS, setup(), { mode: 'add_repo', projectId: 'my org' }), '',
    'a setup under way opens at its step, as always');
  for (const evil of HOSTILE) {
    assert.ok(W.openRefusal([], null, { mode: 'add_repo', projectId: evil }).startsWith(`${evil}: `), 'text, not markup');
  }
});

test('preselection: what opening the wizard does to the form', () => {
  // "+ New organization" after an abandoned "+ repo": back to a new organization.
  assert.deepEqual(W.preselection(addRepoTo('acme'), PROJECTS, null, { mode: 'new_project' }),
    { mode: 'new_project', projectId: '' });
  // "+ repo" on an organization: add-repo mode on it.
  assert.deepEqual(W.preselection(newProjectForm(), PROJECTS, null, { mode: 'add_repo', projectId: 'initech' }),
    { mode: 'add_repo', projectId: 'initech' });
  assert.deepEqual(W.preselection(addRepoTo('acme'), PROJECTS, null, { mode: 'add_repo', projectId: 'initech' }),
    { mode: 'add_repo', projectId: 'initech' });
  // A form already there is resumed as it is.
  assert.equal(W.preselection(addRepoTo('initech'), PROJECTS, null, { mode: 'add_repo', projectId: 'initech' }), null);
  assert.equal(W.preselection(newProjectForm(), PROJECTS, null, { mode: 'new_project' }), null);
  // No options, an organization not listed: unchanged.
  assert.equal(W.preselection(addRepoTo('acme'), PROJECTS, null), null);
  assert.equal(W.preselection(addRepoTo('acme'), PROJECTS, null, {}), null);
  assert.equal(W.preselection(newProjectForm(), PROJECTS, null, { mode: 'add_repo', projectId: 'gone' }), null);
  // A setup under way: the options are ignored.
  assert.equal(W.preselection(addRepoTo('acme'), PROJECTS, setup(), { mode: 'new_project' }), null);
  assert.equal(W.preselection(newProjectForm(), PROJECTS, setup(), { mode: 'add_repo', projectId: 'initech' }), null);
});

test('jiraNote: the Jira check\'s note while the URL and the key are the ones checked', () => {
  const jira = newProjectForm().tracker.jira;
  const text = 'Organization initech also reads ACME: your assigned tickets will be listed in both Unsorted columns.';
  const note = { url: jira.url, key: jira.project_key, text };
  assert.equal(W.jiraNote(note, jira), text);
  assert.equal(W.jiraNote(null, jira), '', 'no check yet');
  assert.equal(W.jiraNote({ ...note, text: '' }, jira), '', 'the check gave none');
  assert.equal(W.jiraNote(note, { ...jira, project_key: 'POS' }), '', 'another key since the check');
  assert.equal(W.jiraNote(note, { ...jira, url: 'https://other.atlassian.net' }), '', 'another Jira since the check');
});

test('wizardTitle: a new organization, or the organization a repo is added to', () => {
  assert.equal(W.wizardTitle(newProjectForm(), PROJECTS), 'New organization');
  assert.equal(W.wizardTitle(addRepoTo('initech'), PROJECTS), 'Add a repo to Initech');
  assert.equal(W.wizardTitle(addRepoTo('gone'), PROJECTS), 'Add a repo to gone', 'not listed: its id');
  const unnamed = [{ ...PROJECTS[0], name: '' }];
  assert.equal(W.wizardTitle(addRepoTo('acme'), unnamed), 'Add a repo to acme');
  // A setup under way: its mode and organization, whatever the form holds.
  assert.equal(W.wizardTitle(newProjectForm(), PROJECTS, setup({ mode: 'add_repo', project_id: 'initech' })),
    'Add a repo to Initech');
  assert.equal(W.wizardTitle(addRepoTo('initech'), PROJECTS, setup({ mode: 'new_project' })), 'New organization');
  for (const evil of HOSTILE) {
    assert.equal(W.wizardTitle(addRepoTo('acme'), [{ ...PROJECTS[0], name: evil }]), `Add a repo to ${evil}`);
  }
});

test('buildPayload: GitLab sends url and project_path', () => {
  const form = newProjectForm();
  form.vcs.provider = 'gitlab';
  Object.assign(form.vcs.gitlab, { url: 'https://gitlab.example.com', project_path: 'acme/app' });
  const p = W.buildPayload(form);
  assert.deepEqual(p.vcs.gitlab, { url: 'https://gitlab.example.com', project_path: 'acme/app' });
  assert.equal('github' in p.vcs, false);
});

test('buildPayload: Trello sends its section without the detected lists', () => {
  const form = newProjectForm();
  form.tracker.provider = 'trello';
  Object.assign(form.tracker.trello, { api_key: 'k', token: 't', board_id: 'b', trigger_labels: ['ai'],
    lists: { todo: '1', in_progress: '2', in_review: '3', done: '4' }, _detected_lists: [{ id: '1' }] });
  const p = W.buildPayload(form);
  assert.equal(p.tracker.provider, 'trello');
  assert.equal('jira' in p.tracker, false);
  assert.equal('_detected_lists' in p.tracker.trello, false);
  assert.deepEqual(p.tracker.trello.lists, { todo: '1', in_progress: '2', in_review: '3', done: '4' });
});

test('fieldErrors: paths are sorted to their steps', () => {
  const got = W.fieldErrors({ error: 'validation_failed', fields: {
    'identity.project_id': 'taken', 'identity.repo_id': 'taken', 'identity.repo_display_name': 'required',
    mode: 'bad', 'tracker.jira.url': 'required', tracker: 'not here',
    'vcs.token': 'required', 'skills.bug_skill': 'bad name', 'telegram.chat_id': 'No chat', fields: 'not an object',
  } });
  assert.deepEqual(got, {
    project: { 'identity.project_id': 'taken', mode: 'bad' },
    tracker: { 'tracker.jira.url': 'required', tracker: 'not here' },
    repo: { 'identity.repo_id': 'taken', 'identity.repo_display_name': 'required', 'vcs.token': 'required',
      'skills.bug_skill': 'bad name' },
    telegram: { 'telegram.chat_id': 'No chat' },
    draft: { fields: 'not an object' },
  });
  assert.deepEqual(W.fieldErrors({ error: 'validation_failed' }), {});
  assert.deepEqual(W.fieldErrors(null), {});
});

test('refusalText: every code has a line that names what the server named', () => {
  const cases = [
    [409, { error: 'busy', project_id: 'acme', repo_id: 'app', state: 'drafting' }, ['acme/app', 'drafting']],
    [409, { error: 'project_exists' }, ['The organization is already on disk.']],
    [409, { error: 'repo_exists' }, ['The repo is already on disk in this organization.']],
    [409, { error: 'env_var_conflict', vars: ['ACME_JIRA_TOKEN', 'ACME_GITHUB_TOKEN'] },
      ['ACME_JIRA_TOKEN, ACME_GITHUB_TOKEN', '.env']],
    [409, { error: 'state', state: 'cloning' }, ['cloning']],
    [404, { error: 'no_setup' }, ['No setup']],
    [400, { error: 'upload', text: 'not one of the listed files' }, ['not one of the listed files']],
    [413, { error: 'upload', text: 'larger than 10 MB' }, ['larger than 10 MB']],
    [400, { error: 'write', text: 'the config check failed', fields: {}, file: 'repos/app.yaml', field: 'vcs' },
      ['the config check failed', 'repos/app.yaml', 'vcs']],
    [409, { error: 'live', live: ['a skill run of ACME-1', 'a reviewer job'] },
      ['a skill run of ACME-1, a reviewer job']],
    [409, { error: 'config', text: 'bad yaml', file: 'global.yaml', field: 'telegram' },
      ['bad yaml', 'global.yaml', 'telegram']],
    [409, { error: 'unsupervised', text: 'Nothing would start the daemon again: restart it by hand.' },
      ['Nothing would start the daemon again: restart it by hand.']],
  ];
  for (const [status, body, names] of cases) {
    const line = W.refusalText(status, body);
    assert.equal(typeof line, 'string');
    assert.ok(!line.includes('\n'), `${body.error}: one line`);
    for (const name of names) assert.ok(line.includes(name), `${body.error}: ${line} names ${name}`);
  }
  assert.ok(W.refusalText(500, null).includes('500'));
  assert.ok(W.refusalText(400, { error: 'invalid_json' }).includes('invalid_json'));
  assert.ok(!W.refusalText(400, { error: 'write', text: 'refused', file: null, field: null }).includes('null'));
  assert.ok(W.refusalText(409, { error: 'state', state: '' }).length > 0);
});

test('draftGroups: the order of the groups and of the rows', () => {
  const groups = W.draftGroups(setup());
  assert.deepEqual(groups.map(g => g.title),
    ['Commands', 'Files a build needs', 'Variables a build needs', 'Tickets', 'The repo', 'Open']);
  assert.deepEqual(groups.map(g => g.rows.map(r => r.key)), [
    ['test_all', 'test_one', 'lint', 'build', 'notes'],
    ['required_files'],
    ['build_env'],
    ['bug_types', 'bug_branch', 'task_branch'],
    ['owns', 'base_layer', 'run_app', 'plans', 'commit', 'traps'],
    ['open'],
  ]);
  assert.equal(groups[0].note,
    'Cleave runs the test, lint and build commands as gates after every session, on the host, as the daemon\'s user.');
  assert.deepEqual(row(groups, 'test_all'),
    { key: 'test_all', label: 'All tests', kind: 'text', value: 'npm test', source: 'package.json' });
  assert.equal(row(groups, 'required_files').kind, 'files');
  assert.equal(row(groups, 'build_env').kind, 'variables');
  assert.equal(row(groups, 'traps').kind, 'list');
  assert.equal(row(groups, 'open').kind, 'list');
  assert.deepEqual(row(groups, 'open').value, [{ key: 'open.0', value: 'the lint command' }]);
  for (const r of rowsOf(groups)) {
    assert.ok(['text', 'area', 'list', 'files', 'variables'].includes(r.kind), r.key);
    assert.equal(typeof r.label, 'string');
    assert.ok(r.label.length > 0, r.key);
  }
});

test('draftGroups: a fact without a value says not found in the repo', () => {
  const s = setup();
  delete s.sources.run_app;
  delete s.sources.traps;
  const groups = W.draftGroups(s);
  assert.equal(row(groups, 'run_app').source, 'not found in the repo');
  assert.equal(row(groups, 'traps').source, 'not found in the repo');
  assert.equal(row(groups, 'owns').source, 'README.md');
});

test('draftGroups: a fact with a value and no file says the session named no file', () => {
  const groups = W.draftGroups(setup());
  assert.equal(row(groups, 'test_one').source, 'the session named no file');
  const files = row(groups, 'required_files').value;
  assert.equal(files[1].source, 'the session named no file');
  assert.equal(files[0].source, 'README.md');
});

test('draftGroups: a repo with its own two skills shows only the YAML facts', () => {
  const s = setup({ both_own: true });
  s.fields = { bug_types: ['Bug'], test_all: 'npm test', lint: 'npm run lint', build: 'make',
    required_files: s.fields.required_files, build_env: s.fields.build_env };
  const groups = W.draftGroups(s);
  assert.deepEqual(groups.map(g => [g.title, g.rows.map(r => r.key)]), [
    ['Commands', ['test_all', 'lint', 'build']],
    ['Files a build needs', ['required_files']],
    ['Variables a build needs', ['build_env']],
    ['Tickets', ['bug_types']],
  ]);
});

test('draftGroups: list items carry the keys a refused write names', () => {
  const groups = W.draftGroups(setup());
  assert.deepEqual(row(groups, 'required_files').value, [
    { key: 'required_files.0.path', path: 'config/local.json', why: 'local config', present: false, uploaded: null,
      source: 'README.md' },
    { key: 'required_files.1.path', path: 'app/key.pem', why: 'signing', present: true,
      uploaded: { size: 10, at: '2026-12-08T10:00:00Z' }, source: 'the session named no file' },
  ]);
  assert.deepEqual(row(groups, 'build_env').value, [
    { key: 'build_env.NPM_TOKEN', name: 'NPM_TOKEN', set: false, source: '.npmrc' },
    { key: 'build_env.CI', name: 'CI', set: true, source: 'not found in the repo' },
  ]);
  assert.deepEqual(row(groups, 'traps').value,
    [{ key: 'traps.0', value: 'Run the tests serially', source: 'README.md' }]);
  assert.deepEqual(row(groups, 'bug_types').value,
    [{ key: 'bug_types.0', value: 'Bug' }, { key: 'bug_types.1', value: 'Defect' }]);
});

test('canWrite: needs what the repo owns and the shared base layer', () => {
  assert.equal(W.canWrite(setup()), true);
  assert.equal(W.canWrite(setup({ state: 'drafting' })), false);
  assert.equal(W.canWrite(null), false);
  for (const key of ['owns', 'base_layer']) {
    const s = setup();
    s.fields[key] = '   ';
    assert.equal(W.canWrite(s), false, key);
    delete s.fields[key];
    assert.equal(W.canWrite(s), false, `${key} missing`);
  }
  assert.equal(W.canWrite(setup({ both_own: true, fields: { bug_types: ['Bug'] } })), true);
});

test('buildValuesNeeded: only the variables the daemon lacks', () => {
  assert.deepEqual(W.buildValuesNeeded(setup()), ['NPM_TOKEN']);
  assert.deepEqual(W.buildValuesNeeded(setup({ variables: [] })), []);
});

test('progressLine: the clone, the session, or the failed step with its error', () => {
  assert.equal(W.progressLine(setup({ state: 'cloning' })), 'Cloning the repo…');
  assert.equal(W.progressLine(setup({ state: 'drafting' })), 'A session is reading the repo…');
  const clone = W.progressLine(setup({ state: 'clone_failed', error: 'ACME_GITHUB_TOKEN is not set' }));
  assert.ok(clone.includes('clone') && clone.includes('ACME_GITHUB_TOKEN is not set'), clone);
  const draft = W.progressLine(setup({ state: 'draft_failed', error: 'the usage limit' }));
  assert.ok(draft.includes('draft') && draft.includes('the usage limit'), draft);
  assert.equal(W.progressLine(setup({ state: 'review' })), '');
});

test('servedLine: served, not served with the reason, not listed', () => {
  const started = { started_at: '2026-12-08T10:00:00+00:00', served: {
    'acme/app': { served: true, bugs: 'cleave:fix-this', tasks: 'cleave:implement-this' },
    'acme/web': { served: false, reason: 'no Telegram chat' },
  } };
  assert.equal(W.servedLine(started, 'acme/app'), 'Served: bugs cleave:fix-this, tasks cleave:implement-this');
  assert.equal(W.servedLine(started, 'acme/web'), 'Not served: no Telegram chat');
  assert.equal(W.servedLine(started, 'acme/api'), 'Not served: the daemon did not list this repo');
  assert.equal(W.servedLine({ started_at: 'x' }, 'acme/app'), 'Not served: the daemon did not list this repo');
});

test('restartOutcome: back only with a later start time; timeout after two minutes', () => {
  const before = '2026-12-08T10:00:00.123456+00:00';
  const same = { started_at: before, served: {} };
  const later = { started_at: '2026-12-08T10:01:00.000001+00:00', served: {} };
  const earlier = { started_at: '2026-12-08T09:00:00+00:00', served: {} };
  assert.equal(W.restartOutcome(before, null, 5000), 'waiting');
  assert.equal(W.restartOutcome(before, same, 5000), 'waiting');
  assert.equal(W.restartOutcome(before, earlier, 5000), 'waiting');
  assert.equal(W.restartOutcome(before, later, 5000), 'back');
  assert.equal(W.restartOutcome(before, later, 130000), 'back');
  assert.equal(W.restartOutcome(before, same, 119999), 'waiting');
  assert.equal(W.restartOutcome(before, same, 120000), 'timeout');
  assert.equal(W.restartOutcome(before, null, 120000), 'timeout');
});

test('no model function returns markup for hostile text', () => {
  for (const evil of HOSTILE) {
    const s = setup({ error: evil, open: [evil], state: 'review' });
    for (const key of Object.keys(s.fields)) {
      if (typeof s.fields[key] === 'string') s.fields[key] = evil;
    }
    s.fields.traps = [evil];
    s.sources.test_all = evil;
    s.files[0].path = evil;
    s.variables[0].name = evil;
    const groups = W.draftGroups(s);
    assert.equal(row(groups, 'test_all').value, evil);
    assert.equal(row(groups, 'test_all').source, evil);
    assert.equal(row(groups, 'owns').value, evil);
    assert.equal(row(groups, 'traps').value[0].value, evil);
    assert.equal(row(groups, 'open').value[0].value, evil);
    assert.equal(row(groups, 'required_files').value[0].path, evil);
    assert.equal(row(groups, 'build_env').value[0].name, evil);
    assert.equal(row(groups, 'build_env').value[0].key, `build_env.${evil}`);
    assert.ok(W.progressLine(setup({ state: 'draft_failed', error: evil })).endsWith(evil));
    assert.ok(W.refusalText(400, { error: 'upload', text: evil }).endsWith(evil));
    assert.ok(W.refusalText(409, { error: 'live', live: [evil] }).includes(evil));
    assert.ok(W.refusalText(409, { error: 'busy', project_id: evil, repo_id: 'app', state: 'review' }).includes(evil));
    assert.equal(W.servedLine({ served: { 'acme/app': { served: false, reason: evil } } }, 'acme/app'),
      `Not served: ${evil}`);
    assert.deepEqual(W.fieldErrors({ fields: { 'vcs.token': evil } }), { repo: { 'vcs.token': evil } });
    const all = JSON.stringify([groups, W.progressLine(setup({ state: 'clone_failed', error: evil })),
      W.refusalText(409, { error: 'config', text: evil, file: evil, field: evil })]);
    assert.ok(!all.includes('&lt;') && !all.includes('&quot;'), 'nothing is escaped: the page escapes');
  }
});

test('draftGroups: no setup gives no groups', () => {
  assert.deepEqual(W.draftGroups(null), []);
});

test('progressLine: a review with an error shows the error', () => {
  const cut = 'the write was cut by a restart: press Write config again';
  assert.equal(W.progressLine(setup({ state: 'review', error: cut })), cut);
  assert.equal(W.progressLine(setup({ state: 'review', error: '' })), '');
});

// The api.js helpers of the wizard and the restart, over a stubbed fetch.
const API = await import('../../dashboard/static/js/api.js');

function stubFetch(status, text) {
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url, method: init.method || 'GET', headers: init.headers || {}, body: init.body });
    return new Response(text, { status });
  };
  return calls;
}

const HELPERS = [
  ['loadSetup', [], 'GET', '/api/projects/setup', undefined],
  ['startSetup', [{ mode: 'new_project' }], 'POST', '/api/projects/setup', { mode: 'new_project' }],
  ['retrySetup', [], 'POST', '/api/projects/setup/retry', {}],
  ['redraftSetup', [], 'POST', '/api/projects/setup/redraft', {}],
  ['saveSetupFields', [{ owns: 'the app' }], 'PUT', '/api/projects/setup/fields', { fields: { owns: 'the app' } }],
  ['loadSetupPreview', [], 'GET', '/api/projects/setup/preview', undefined],
  ['writeSetup', [{ NPM_TOKEN: 'x y' }], 'POST', '/api/projects/setup/write', { build_values: { NPM_TOKEN: 'x y' } }],
  ['discardSetup', [], 'POST', '/api/projects/setup/discard', {}],
  ['closeSetup', [], 'POST', '/api/projects/setup/close', {}],
  ['restartDaemon', [], 'POST', '/api/daemon/restart', {}],
  ['loadDaemonStarted', [], 'GET', '/api/daemon/started', undefined],
];

for (const [name, args, method, url, body] of HELPERS) {
  test(`api.${name}: ${method} ${url}, answers {status, body}`, async () => {
    const calls = stubFetch(409, JSON.stringify({ error: 'busy' }));
    const answer = await API[name](...args);
    assert.deepEqual(answer, { status: 409, body: { error: 'busy' } });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, url);
    assert.equal(calls[0].method, method);
    if (body === undefined) {
      assert.equal(calls[0].body, undefined);
    } else {
      assert.deepEqual(JSON.parse(calls[0].body), body);
      assert.equal(calls[0].headers['Content-Type'], 'application/json');
    }
  });
}

test('api.uploadSetupFile: PUT with the path in the query and the file as the raw body', async () => {
  const calls = stubFetch(200, JSON.stringify({ setup: { state: 'review' } }));
  const blob = new Blob(['sdk.dir=/x']);
  const answer = await API.uploadSetupFile('app/local.properties', blob);
  assert.deepEqual(answer, { status: 200, body: { setup: { state: 'review' } } });
  assert.equal(calls[0].url, '/api/projects/setup/upload?path=app%2Flocal.properties');
  assert.equal(calls[0].method, 'PUT');
  assert.equal(calls[0].body, blob);
});

test('api helpers: a body that is not JSON is answered with its status and a null body', async () => {
  stubFetch(500, 'Internal Server Error');
  assert.deepEqual(await API.restartDaemon(), { status: 500, body: null });
  stubFetch(413, '');
  assert.deepEqual(await API.uploadSetupFile('a', new Blob(['x'])), { status: 413, body: null });
});

test('api helpers: a request that does not reach the server is status 0', async () => {
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch'); };
  assert.deepEqual(await API.loadDaemonStarted(), { status: 0, body: null });
});

test('api: createProject is gone', () => {
  assert.equal(API.createProject, undefined);
});

test('fileStatus: a row reads its status from the view by its current path', () => {
  const s = setup();
  assert.deepEqual(W.fileStatus(s, 'app/key.pem'), { present: true, uploaded: { size: 10, at: '2026-12-08T10:00:00Z' } });
  assert.deepEqual(W.fileStatus(s, 'config/local.json'), { present: false, uploaded: null });
  assert.deepEqual(W.fileStatus(s, 'a/path/typed/since'), { present: false, uploaded: null });
  assert.deepEqual(W.fileStatus(s, ''), { present: false, uploaded: null });
});

test('isServed: only a repo the daemon lists as served', () => {
  const started = { served: { 'acme/app': { served: true, bugs: 'b', tasks: 't' },
    'acme/web': { served: false, reason: 'no Telegram chat' } } };
  assert.equal(W.isServed(started, 'acme/app'), true);
  assert.equal(W.isServed(started, 'acme/web'), false);
  assert.equal(W.isServed(started, 'acme/api'), false);
  assert.equal(W.isServed(null, 'acme/app'), false);
});

test('unsetVariablesLine: the unset variables with no value typed', () => {
  const s = setup({ variables: [{ name: 'NPM_TOKEN', set: false }, { name: 'KEY', set: false }, { name: 'CI', set: true }] });
  assert.equal(W.unsetVariablesLine(s, {}), '2 variable(s) are not set in the daemon\'s environment and have no ' +
    'value here: a run stops on a missing variable. Give a value or remove the row.');
  assert.ok(W.unsetVariablesLine(s, { KEY: 'x' }).startsWith('1 variable(s)'));
  assert.equal(W.unsetVariablesLine(s, { KEY: 'x', NPM_TOKEN: 'y' }), '');
});

// The page's DOM helpers over a minimal fake document: a null, undefined or false child renders nothing.
class FakeNode {}
class FakeElement extends FakeNode {
  constructor(tag) { super(); this.tag = tag; this.childNodes = []; this.className = ''; }
  append(...kids) { this.childNodes.push(...kids); }
  addEventListener() {}
  setAttribute(k, v) { this[`@${k}`] = v; }
}
class FakeText extends FakeNode { constructor(text) { super(); this.text = text; } }
globalThis.Node = FakeNode;
globalThis.document = { createElement: tag => new FakeElement(tag), createTextNode: t => new FakeText(t) };
const PAGE = await import('../../dashboard/static/js/project-wizard.js');

test('el and put: null, undefined and false children render nothing', () => {
  const child = PAGE.el('span', {}, 'x');
  const node = PAGE.el('div', { class: 'a' }, null, 'text', undefined, [child, null], false, 0);
  assert.deepEqual(node.childNodes.map(n => n.text ?? n.tag), ['text', 'span', '0']);
  const parent = PAGE.el('div');
  PAGE.put(parent, null, undefined, false, 'more', child);
  assert.deepEqual(parent.childNodes.map(n => n.text ?? n.tag), ['more', 'span']);
});

test('el: a hostile string is a text node, never markup', () => {
  const node = PAGE.el('div', {}, HOSTILE[0]);
  assert.ok(node.childNodes[0] instanceof FakeText);
  assert.equal(node.childNodes[0].text, HOSTILE[0]);
});

test('unsetVariablesLine: a row whose name is still empty is not counted', () => {
  const s = setup({ variables: [{ name: '', set: false }, { name: '  ', set: false }, { name: 'KEY', set: false }] });
  assert.ok(W.unsetVariablesLine(s, {}).startsWith('1 variable(s)'));
  assert.equal(W.unsetVariablesLine(setup({ variables: [{ name: '', set: false }] }), {}), '');
});

// --- git.cleave_attribution: the Organization step's checkbox ---

test('emptyForm: the attribution follows the daemon-wide default', () => {
  assert.deepEqual(W.emptyForm().git, { cleave_attribution: null });
});

test('attributionValue: a box left at the daemon-wide default sends nothing, else its state', () => {
  assert.equal(W.attributionValue(true, true), null);
  assert.equal(W.attributionValue(false, true), false);
  assert.equal(W.attributionValue(true, false), true);
  assert.equal(W.attributionValue(false, false), null);
  assert.equal(W.attributionChecked(W.emptyForm(), true), true);
  assert.equal(W.attributionChecked(W.emptyForm(), false), false);
  const form = W.emptyForm();
  form.git.cleave_attribution = false;
  assert.equal(W.attributionChecked(form, true), false);
});

test('buildPayload: a new organization sends git only when its box differs from the default', () => {
  assert.equal('git' in W.buildPayload(newProjectForm()), false, 'checked, as the default is: nothing sent');
  const unsigned = newProjectForm();
  unsigned.git.cleave_attribution = false;
  assert.deepEqual(W.buildPayload(unsigned).git, { cleave_attribution: false });
  const signed = newProjectForm();
  signed.git.cleave_attribution = true;
  assert.deepEqual(W.buildPayload(signed).git, { cleave_attribution: true });
  const added = addRepoForm();
  added.git.cleave_attribution = false;
  assert.equal('git' in W.buildPayload(added), false, 'a repo added takes its organization\'s');
});

test('fieldErrors: the attribution is the Organization step\'s', () => {
  assert.deepEqual(W.fieldErrors({ fields: { 'git.cleave_attribution': 'must be true or false' } }),
    { project: { 'git.cleave_attribution': 'must be true or false' } });
});

// --- the repo id and the repo name: the Repository step's, filled from the forge's path ---

test('lastSegment: the path\'s last part, as typed', () => {
  assert.equal(W.lastSegment('team/sample-app'), 'sample-app');
  assert.equal(W.lastSegment('team/Sub/My_App'), 'My_App');
  assert.equal(W.lastSegment('app'), 'app', 'GitHub\'s repo field: the name itself');
  assert.equal(W.lastSegment('acme/app/'), 'app', 'a trailing slash names no part');
  assert.equal(W.lastSegment(' acme/app '), 'app');
  assert.equal(W.lastSegment(''), '');
  assert.equal(W.lastSegment('/'), '');
});

test('repoSlug: a repo id the server takes, or none', () => {
  const SLUG = /^[a-z][a-z0-9-]{0,62}$/;     // dashboard/project_create_payload.py's SLUG_RE
  assert.equal(W.repoSlug('sample-app'), 'sample-app');
  assert.equal(W.repoSlug('My_App'), 'my-app');
  assert.equal(W.repoSlug('My  App.v2'), 'my-app-v2', 'each run of other characters is one dash');
  assert.equal(W.repoSlug('-app-'), 'app');
  assert.equal(W.repoSlug('2048-game'), 'game', 'it starts with a letter');
  assert.equal(W.repoSlug('9-_-x1'), 'x1');
  assert.equal(W.repoSlug(`a${'b'.repeat(61)}-cd`), `a${'b'.repeat(61)}`, 'cut to 63, no dash left at its end');
  assert.equal(W.repoSlug('x'.repeat(100)), 'x'.repeat(63));
  for (const none of ['', '---', '2048', '__', 'ÄÖ']) assert.equal(W.repoSlug(none), '', none);
  for (const name of ['sample-app', 'My_App', '2048-game', 'Ünïcode Repo', `a${'b'.repeat(80)}`]) {
    assert.match(W.repoSlug(name), SLUG, name);
  }
});

test('repoFromPath: the path gives the repo id and the repo name, which the wizard does not ask for', () => {
  assert.deepEqual(W.repoFromPath('team/sample-app'),
    { repo_id: 'sample-app', repo_display_name: 'sample-app' });
  assert.deepEqual(W.repoFromPath('team/Sub/My_App'), { repo_id: 'my-app', repo_display_name: 'My_App' });
  assert.deepEqual(W.repoFromPath('games/2048'), { repo_id: '', repo_display_name: '2048' },
    'no id the server takes: the repo id is left empty');
  assert.deepEqual(W.repoFromPath(''), { repo_id: '', repo_display_name: '' });
});
