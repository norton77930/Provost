// Required first by every test here that runs git. A git hook or `git rebase -x` exports GIT_DIR and friends,
// which override `git -C <fixture>`, so a fixture would write into that real repository. Same list as
// GIT_REPO_ENV in tests/adaptive/_support.py, read from git itself.
const { execFileSync } = require("child_process");
for (const name of execFileSync("git", ["rev-parse", "--local-env-vars"], { encoding: "utf8" }).split(/\s+/).filter(Boolean)) delete process.env[name];
