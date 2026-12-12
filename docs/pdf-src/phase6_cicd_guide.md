<!-- AegisOps — Phase 6 CI/CD Guide -->

<div class="cover">
<div class="t1">AegisOps</div>
<div class="t2">Phase 6 — CI/CD and Final Integration<br/>Step-by-step guide</div>
<div class="t3">GitHub → Jenkins → Docker Hub → Kubernetes (minikube) · Ansible · ELK<br/>For the WSL2 setup used in Phases 3–5 · December 2026</div>
<div class="box">
<b>What you will have at the end</b><br/>
Pushing a commit to GitHub automatically starts Jenkins. Jenkins runs the tests. If a test fails, nothing is published or deployed.
If all tests pass, Jenkins builds Docker images tagged with the commit, pushes them to Docker Hub and rolls them out to Kubernetes.
It then checks the rollout and runs a smoke test, and rolls back automatically if the smoke test fails.
Ansible can rebuild the whole environment with one command. The logs of the new version stay searchable in Kibana.
</div>
</div>

<h1 class="first">Contents</h1>

[TOC]

# What Phase 6 asks for

The project plan (section 8, *Phase 6 — CI/CD and Final Integration*) lists these tasks and expected outputs:

| Plan requirement | Where this guide covers it |
|---|---|
| Store source code and infrastructure definitions in GitHub; use incremental commits and branches | Step 1 |
| Configure a GitHub webhook to trigger Jenkins when code changes | Step 8 |
| Jenkins pipeline: checkout, dependency installation, tests, Docker image builds, image publishing | Steps 2, 6 |
| Tag images with a commit SHA or build number and push them to Docker Hub using Jenkins credentials | Steps 3, 5, 6 |
| Deploy updated images to Kubernetes, verify rollout status, run smoke tests after deployment | Steps 5, 6 |
| Use Ansible for repeatable environment setup | Step 9 |
| ELK captures logs from the deployed environment; Kibana dashboards remain usable | Step 10 |
| Repeatable demonstration: normal workflow → injected failure → detection → RCA → remediation → recovery | Step 11 |
| **Completion gate:** one end-to-end code change from GitHub commit through Jenkins build and Kubernetes deployment | Step 11.1 |

## The pipeline at a glance

```
 you: git push ──> GitHub ──(webhook, through an ngrok tunnel)──> Jenkins (Docker container on WSL, port 8090)
                                                                     │
       ┌─────────────────────────────────────────────────────────────┘
       ▼
  1 Checkout ─> 2 Tests (in parallel) ───────────── a failure stops the build here: nothing is published
                 • 6 Node services: npm ci + node --test
                 • AIOps engine: 27 pytest tests
                 • Remediation engine: 16 pytest tests
              ─> 3 Build images   <dockerhub-user>/aegisops-<service>:<commit>-<build>   (main branch only)
              ─> 4 Push to Docker Hub (Jenkins credential "dockerhub")
              ─> 5 Deploy to minikube (credential "minikube-kubeconfig")  ─> kubectl rollout status
              ─> 6 Smoke test through the API gateway (create user → product → order)
                     └─ on failure: kubectl rollout undo  (automatic rollback)
```

## How long it takes

| Part | Time (first time) |
|---|---|
| Accounts (GitHub, Docker Hub, ngrok) and tokens | 20–30 min |
| Git repository and first push | 15 min |
| Node tests and smoke-test script | 20 min |
| Jenkins container, plugins, credentials, job | 45–60 min |
| Webhook | 15 min |
| Ansible | 20–30 min |
| First successful pipeline run and demonstrations | 45–60 min |
| **Total** | **about 3–4 hours** |

## What was already checked on this machine

Parts of this guide were tested on the project's WSL2 machine on 12 Dec 2026:

<div class="ok">
<p><b>Tested and working:</b></p>
<p>• The Node test (Step 2.1) runs with <code>npm ci</code> and <code>node --test</code> as a non-root user in <code>node:22-alpine</code>: 2/2 pass.</p>
<p>• Both Python suites pass in clean <code>python:3.11-slim</code> / <code>3.12-slim</code> containers, as a non-root user, exactly as the Jenkinsfile runs them: 27/27 and 16/16.</p>
<p>• The smoke test (Step 2.2) runs the whole order workflow against minikube and passes.</p>
<p>• The Jenkins image (Step 4) builds. Inside it, <code>docker</code>, <code>buildx</code> and <code>kubectl</code> work, and from the <code>minikube</code> network it reaches the gateway (<code>192.168.49.2:30080</code>) and the API server (<code>192.168.49.2:8443</code>).</p>
<p>• The Ansible playbook (Step 9) passes <code>ansible-playbook --syntax-check</code>.</p>
</div>

<div class="note">
<p><b>Not yet tested:</b> a complete Jenkins run. That needs your GitHub, Docker Hub and ngrok accounts and clicks in the Jenkins web UI. Where a click-path in the UI may differ slightly between Jenkins versions, the guide says what to look for.</p>
</div>

# Step 0 — Before you start

## 0.1 Accounts and tokens you need

1. **GitHub account.** Create a *personal access token (classic)*: GitHub → your photo → *Settings* → *Developer settings* → *Personal access tokens* → *Tokens (classic)* → *Generate new token*. Tick the scopes **`repo`** and **`admin:repo_hook`**. Copy the token: it is shown only once.
2. **Docker Hub account** (free). Then *Account settings* → *Personal access tokens* → *Generate new token*, with permission **Read & Write**. Copy it. Repositories are created automatically on the first push and are **public** on a free account. That is what we want here, because then minikube can pull the images without a pull secret.
3. **ngrok account** (free), for the webhook. GitHub is on the internet but Jenkins runs inside WSL on your laptop, so GitHub cannot reach Jenkins directly. ngrok gives Jenkins a public HTTPS address. If you cannot use ngrok, Step 8.3 shows a polling fallback.

## 0.2 Starting state

Everything from Phase 5 should be running. Check:

```bash
cd ~/AegisOps
docker ps --format '{{.Names}}' | grep -E 'elasticsearch|logstash|filebeat'   # ELK on the host
minikube status                                                             # host: Running
kubectl -n aegisops get pods                                                # all Running
curl -s http://$(minikube ip):30080/health                                  # {"status":"healthy",...}
```

If they are not running, Step 9 (Ansible) starts everything with one command, or start the pieces by hand as in `docs/PHASES_3_4_5.md` section 7.

## 0.3 Ports used

| Port | What |
|---|---|
| 8090 | **Jenkins web UI.** Not 8080: port 8080 is already used by cAdvisor in `docker-compose.monitoring.yml`. |
| 50000 | Jenkins agent port (not really needed here) |
| 5601 | Kibana |
| 9200 | Elasticsearch |
| `192.168.49.2:30080` | API gateway on minikube (`minikube ip` prints the IP) |

# Step 1 — Put the project on GitHub

## 1.1 Create a `.gitignore` first

Some folders must **never** go into Git: virtual environments, `node_modules`, run data and local secrets. Several services have a real `.env` file with database settings. Each has an `.env.example` beside it, which *is* committed. Create `~/AegisOps/.gitignore`:

```gitignore
# dependencies and environments
node_modules/
venv/
.venv/
__pycache__/
*.pyc
.pytest_cache/
.npm-cache/

# local secrets (the .env.example files ARE committed)
.env
**/.env

# runtime data and large experiment output
services/anomaly-detection/data/
services/anomaly-detection/evaluation/runs/*/windows_*.jsonl
services/anomaly-detection/evaluation/runs/*/engine.log
*.console.log
reports/

# editor / tool files
*.swp
.idea/
.vscode/
claude-memory/

# Kubernetes credentials must never be committed
kubeconfig*
```

The evaluation reports (`*.md`, `*.json` in `evaluation/runs/` and `infrastructure/k8s/reports/`) stay in Git, because they are the project's evidence. Only the large raw files are excluded.

## 1.2 Create the repository and make the first commit

1. On GitHub: **New repository** → name `AegisOps` → *Private* or *Public* (either works) → do **not** add a README (the project already has files) → *Create*.
2. In WSL:

```bash
cd ~/AegisOps
git init -b main
git config user.name  "Your Name"
git config user.email "you@example.com"
git add .
git status            # CHECK: no .env, no venv/, no node_modules/ in the list
git commit -m "AegisOps: Phases 1-5 (services, ELK, AIOps engine, remediation, k8s)"
git remote add origin https://github.com/<your-user>/AegisOps.git
git push -u origin main      # username = your GitHub user, password = the token from 0.1
```

<div class="note"><p><b>Check before pushing:</b> run <code>git ls-files | grep -E '\.env$|venv/|node_modules/'</code>. It must print nothing. If it prints anything, add the path to <code>.gitignore</code>, run <code>git rm -r --cached &lt;path&gt;</code> and commit again.</p></div>

## 1.3 Work with branches (the plan asks for this)

Use a short-lived branch for every change and merge it into `main` with a pull request:

```bash
git switch -c feature/ci-pipeline        # new branch
# ... edit files ...
git add -A && git commit -m "CI: add Jenkinsfile and service tests"
git push -u origin feature/ci-pipeline   # Jenkins tests this branch (no deploy)
# on GitHub: open a Pull Request -> merge into main -> Jenkins tests + builds + deploys main
```

The Jenkinsfile below runs the **tests on every branch**, but **publishes and deploys only `main`**.

# Step 2 — Tests that CI can run

The two Python engines already have unit tests: 27 for the AIOps engine and 16 for the remediation engine. The six Node services have none: their `package.json` test script is a placeholder that always fails. Add a small health test to each service, and a smoke test for after deployment.

## 2.1 A Node test for each service

Node 22 has a built-in test runner, so **no new dependency** is needed. Each service exports its Express `app` from `src/app.js`, so the test can start it on a random port without a database. Create `services/<service>/test/health.test.js` in **each of the six services**, with this content:

```javascript
const test = require("node:test");
const assert = require("node:assert");
const app = require("../src/app");

async function get(path) {
  const server = app.listen(0);                 // random free port
  try {
    const res = await fetch(`http://127.0.0.1:${server.address().port}${path}`);
    return { status: res.status, body: await res.json() };
  } finally {
    server.close();
  }
}

test("GET /health answers 200 (liveness)", async () => {
  const { status } = await get("/health");
  assert.strictEqual(status, 200);
});

test("GET /version reports the build version", async () => {
  const { status, body } = await get("/version");
  assert.strictEqual(status, 200);
  assert.ok(body.version, "version must be present");
});
```

Then change the `"test"` line in **each** service's `package.json`:

```json
"test": "node --test --test-force-exit"
```

(`--test-force-exit` ends the run even though the PostgreSQL pool object is still open.) Try it once for one service:

```bash
cd ~/AegisOps/services/user-service
docker run --rm -v "$PWD":/w -w /w node:22-alpine sh -c "npm ci && npm test"
# expected: "# pass 2  # fail 0"
```

A quick way to do this for all six services, once `services/user-service/test/health.test.js` exists:

```bash
cd ~/AegisOps
for s in api-gateway user-service product-service order-service payment-service notification-service; do
  mkdir -p services/$s/test
  [ -f services/$s/test/health.test.js ] || cp services/user-service/test/health.test.js services/$s/test/
  sed -i 's#"test": "echo \\"Error: no test specified\\" && exit 1"#"test": "node --test --test-force-exit"#' services/$s/package.json
done
grep -h '"test"' services/*/package.json      # all six must show node --test
```

The Dockerfiles copy only `src/`, so the `test/` folders do not end up in the images.

## 2.2 Smoke test after deployment

Create `scripts/ci/smoke_test.sh`. It drives the complete business workflow through the gateway. A successful order proves that the gateway, user, product, order, payment and notification services and PostgreSQL all work together.

```bash
#!/usr/bin/env bash
# Post-deployment smoke test: the full order workflow through the API gateway.
# Usage: scripts/ci/smoke_test.sh http://<minikube-ip>:30080
set -euo pipefail
GW="${1:?gateway URL, e.g. http://192.168.49.2:30080}"
fail() { echo "SMOKE TEST FAILED: $*"; exit 1; }

curl -sf -m 10 "$GW/health" >/dev/null || fail "gateway /health"
echo "ok  gateway healthy"

U=$(curl -sf -m 10 -H 'Content-Type: application/json' \
      -d "{\"name\":\"Smoke User\",\"email\":\"smoke_$(date +%s%N)@example.com\"}" \
      "$GW/api/users") || fail "create user"
UID_=$(echo "$U" | python3 -c 'import sys,json;print(json.load(sys.stdin)["user"]["id"])')
echo "ok  user $UID_ created"

P=$(curl -sf -m 10 -H 'Content-Type: application/json' \
      -d '{"name":"Smoke Product","price":10,"stock":100}' "$GW/api/products") || fail "create product"
PID_=$(echo "$P" | python3 -c 'import sys,json;print(json.load(sys.stdin)["product"]["id"])')
echo "ok  product $PID_ created"

CODE=$(curl -s -m 20 -o /tmp/smoke_order.json -w '%{http_code}' -H 'Content-Type: application/json' \
      -d "{\"userId\":$UID_,\"productId\":$PID_,\"quantity\":1}" "$GW/api/orders")
[ "$CODE" = "201" ] || fail "create order returned HTTP $CODE: $(cat /tmp/smoke_order.json)"
echo "ok  order created (HTTP 201) - user, product, order, payment and notification all work"
```

```bash
chmod +x scripts/ci/smoke_test.sh
scripts/ci/smoke_test.sh http://$(minikube ip):30080
```

Expected output: four `ok` lines. Commit both changes on a branch (Step 1.3).

# Step 3 — Docker Hub naming and tags

Images are published as:

```
<dockerhub-user>/aegisops-<service>:<short-commit>-<build-number>
e.g.  alice/aegisops-payment-service:3f9c2ab-14
```

* **Commit SHA**: you can always tell which code is running (`git show 3f9c2ab`).
* **Build number**: two builds of the same commit, for example a re-run, still get different tags.
* The same tag is passed to the Node services as `APP_VERSION`. Every log line and every `service_started` event then carries it, which is what the AIOps engine's deployment evidence uses.

The eight images are: `api-gateway`, `user-service`, `product-service`, `order-service`, `payment-service`, `notification-service`, `aiops-engine` and `remediation-engine`.

Nothing has to be created on Docker Hub in advance: the first `docker push` creates each repository.

# Step 4 — Run Jenkins in Docker on WSL

Jenkins runs as a container. It uses **the WSL Docker Engine through the mounted socket**: images it builds are built by your normal Docker. It is attached to the **`minikube` Docker network**, so it can reach the Kubernetes API server and the gateway directly.

## 4.1 Jenkins image

Create `ci/jenkins/Dockerfile`:

```dockerfile
# Jenkins controller for AegisOps: adds the Docker CLI (uses the host's Docker
# Engine through the mounted socket), kubectl and python3/curl for smoke tests.
FROM jenkins/jenkins:lts-jdk17
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker/buildx-bin /buildx /usr/libexec/docker/cli-plugins/docker-buildx
RUN curl -fsSLo /usr/local/bin/kubectl \
      "https://dl.k8s.io/release/$(curl -fsSL https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl" \
 && chmod +x /usr/local/bin/kubectl
USER jenkins
```

## 4.2 Start it

```bash
cd ~/AegisOps
docker build -t aegisops-jenkins ci/jenkins
docker run -d --name jenkins --restart unless-stopped \
  -p 8090:8080 -p 50000:50000 \
  -v jenkins_home:/var/jenkins_home \
  -v /var/run/docker.sock:/var/run/docker.sock \
  --group-add "$(stat -c %g /var/run/docker.sock)" \
  --network minikube \
  aegisops-jenkins
```

| Option | Why |
|---|---|
| `-p 8090:8080` | Jenkins UI at `http://localhost:8090`, which also opens from the Windows browser |
| `-v jenkins_home:...` | Jobs, credentials and plugins survive a container restart |
| `-v /var/run/docker.sock...` and `--group-add` | Jenkins may use Docker: the socket's group id is added to the `jenkins` user |
| `--network minikube` | Jenkins can reach `192.168.49.2` (the Kubernetes API server and the NodePorts) |

Check that the tools work inside:

```bash
docker exec jenkins docker version --format '{{.Server.Version}}'     # prints the Docker version
docker exec jenkins kubectl version --client                          # prints the kubectl version
docker exec jenkins curl -s http://192.168.49.2:30080/health          # {"status":"healthy",...}
```

<div class="note"><p><b>Order matters after a reboot:</b> the <code>minikube</code> network exists only while minikube exists. Start minikube first (<code>minikube start</code>), then <code>docker start jenkins</code>. If you ever run <code>minikube delete</code>, recreate the Jenkins container (the <code>jenkins_home</code> volume keeps everything).</p></div>

## 4.3 First login and plugins

1. Get the initial password: `docker exec jenkins cat /var/jenkins_home/secrets/initialAdminPassword`
2. Open `http://localhost:8090`, paste it and choose **Install suggested plugins**. They include Pipeline, Git, GitHub Branch Source, Credentials Binding, Timestamper and JUnit.
3. Create your admin user.
4. *Manage Jenkins* → *Plugins* → *Available plugins*: install **Docker Pipeline**. The Jenkinsfile needs it to run the test stages inside `node` and `python` containers. Restart Jenkins when asked.

# Step 5 — Jenkins credentials

*Manage Jenkins* → *Credentials* → *System* → *Global credentials* → **Add Credentials**. Create three:

| ID (type exactly) | Kind | Contents |
|---|---|---|
| `github` | Username with password | Username = your GitHub user; password = the GitHub token from 0.1 |
| `dockerhub` | Username with password | Username = your Docker Hub user; password = the Docker Hub token from 0.1 |
| `minikube-kubeconfig` | Secret file | the file made below |

**Making the kubeconfig file.** Your normal kubeconfig points at `https://127.0.0.1:<random port>`, which only works from WSL itself. Jenkins is on the minikube network, so it must use the node address `https://192.168.49.2:8443`. The certificate is valid for that address; this was checked.

```bash
kubectl config view --flatten --minify > ~/kubeconfig-jenkins.yaml
sed -i "s#server: https://127.0.0.1:[0-9]*#server: https://$(minikube ip):8443#" ~/kubeconfig-jenkins.yaml
grep server: ~/kubeconfig-jenkins.yaml        # server: https://192.168.49.2:8443
```

Upload `~/kubeconfig-jenkins.yaml` as the secret file, then **delete the local copy** (`rm ~/kubeconfig-jenkins.yaml`): it contains the cluster's admin certificate.

<div class="note"><p><b>Security note for the report:</b> this gives Jenkins admin rights on the demo cluster, which is acceptable for minikube on a laptop. In production you would give Jenkins its own ServiceAccount with a Role that can only patch Deployments in <code>aegisops</code> and <code>aiops-system</code>. That is the same least-privilege pattern the remediation engine already uses (<code>infrastructure/k8s/aiops/40-remediation-rbac.yaml</code>).</p></div>

# Step 6 — The Jenkinsfile

Create `Jenkinsfile` in the **repository root**. Replace `YOUR_DOCKERHUB_USER` on line 8.

```groovy
// AegisOps CI/CD: test every branch; build, publish, deploy and smoke-test main.
pipeline {
  agent any
  options { timestamps(); disableConcurrentBuilds(); buildDiscarder(logRotator(numToKeepStr: '20')) }

  environment {
    DOCKERHUB_USER = 'YOUR_DOCKERHUB_USER'
    APP_SERVICES   = 'api-gateway user-service product-service order-service payment-service notification-service'
    GATEWAY_URL    = 'http://192.168.49.2:30080'
  }

  stages {
    stage('Checkout') {
      steps {
        checkout scm
        script {
          env.TAG = sh(script: 'git rev-parse --short=7 HEAD', returnStdout: true).trim() + "-${env.BUILD_NUMBER}"
          currentBuild.displayName = "#${env.BUILD_NUMBER} ${env.TAG}"
        }
      }
    }

    stage('Tests') {
      parallel {
        stage('Node services') {
          agent { docker { image 'node:22-alpine'; reuseNode true } }
          environment { npm_config_cache = "${WORKSPACE}/.npm-cache" }
          steps {
            sh '''
              set -e
              for s in $APP_SERVICES; do
                echo "=== $s"
                (cd services/$s && npm ci --no-audit --no-fund && npm test)
              done
            '''
          }
        }
        stage('AIOps engine') {
          agent { docker { image 'python:3.11-slim'; reuseNode true } }
          steps {
            sh '''
              set -e
              mkdir -p reports
              python -m venv /tmp/venv
              /tmp/venv/bin/pip install --no-cache-dir -q -r services/anomaly-detection/requirements.txt
              cd services/anomaly-detection
              /tmp/venv/bin/python -m pytest -q tests -p no:cacheprovider --junitxml=../../reports/aiops-engine.xml
            '''
          }
        }
        stage('Remediation engine') {
          agent { docker { image 'python:3.11-slim'; reuseNode true } }
          steps {
            sh '''
              set -e
              mkdir -p reports
              python -m venv /tmp/venv
              /tmp/venv/bin/pip install --no-cache-dir -q -r services/remediation-engine/requirements.txt
              cd services/remediation-engine
              /tmp/venv/bin/python -m pytest -q tests -p no:cacheprovider --junitxml=../../reports/remediation-engine.xml
            '''
          }
        }
      }
      post { always { junit allowEmptyResults: true, testResults: 'reports/*.xml' } }
    }

    stage('Build images') {
      when { branch 'main' }
      steps {
        sh '''
          set -e
          scripts/sync-shared.sh
          for s in $APP_SERVICES; do
            docker build -t $DOCKERHUB_USER/aegisops-$s:$TAG --build-arg APP_VERSION=$TAG services/$s
          done
          docker build -t $DOCKERHUB_USER/aegisops-aiops-engine:$TAG       services/anomaly-detection
          docker build -t $DOCKERHUB_USER/aegisops-remediation-engine:$TAG services/remediation-engine
        '''
      }
    }

    stage('Push to Docker Hub') {
      when { branch 'main' }
      steps {
        withCredentials([usernamePassword(credentialsId: 'dockerhub',
                         usernameVariable: 'DH_USER', passwordVariable: 'DH_TOKEN')]) {
          sh '''
            set -e
            echo "$DH_TOKEN" | docker login -u "$DH_USER" --password-stdin
            for s in $APP_SERVICES aiops-engine remediation-engine; do
              docker push $DOCKERHUB_USER/aegisops-$s:$TAG
            done
          '''
        }
      }
      post { always { sh 'docker logout || true' } }
    }

    stage('Deploy application') {
      when { branch 'main' }
      steps {
        withCredentials([file(credentialsId: 'minikube-kubeconfig', variable: 'KUBECONFIG')]) {
          sh '''
            set -e
            for s in $APP_SERVICES; do
              # one patch = one rollout: new image + version label (used by Prometheus)
              kubectl -n aegisops patch deployment $s -p \
                "{\\"spec\\":{\\"template\\":{\\"metadata\\":{\\"labels\\":{\\"version\\":\\"$TAG\\"}},\\"spec\\":{\\"containers\\":[{\\"name\\":\\"$s\\",\\"image\\":\\"$DOCKERHUB_USER/aegisops-$s:$TAG\\"}]}}}}"
            done
            for s in $APP_SERVICES; do
              kubectl -n aegisops rollout status deployment/$s --timeout=240s
            done
          '''
        }
      }
    }

    stage('Deploy AIOps engines') {
      // only when their code changed: a restart makes the detector re-learn its baseline (3-8 min)
      when { allOf { branch 'main'
                     anyOf { changeset 'services/anomaly-detection/**'; changeset 'services/remediation-engine/**' } } }
      steps {
        withCredentials([file(credentialsId: 'minikube-kubeconfig', variable: 'KUBECONFIG')]) {
          sh '''
            set -e
            kubectl -n aiops-system set image deployment/aiops-engine       aiops-engine=$DOCKERHUB_USER/aegisops-aiops-engine:$TAG
            kubectl -n aiops-system set image deployment/remediation-engine remediation-engine=$DOCKERHUB_USER/aegisops-remediation-engine:$TAG
            kubectl -n aiops-system rollout status deployment/aiops-engine --timeout=240s
            kubectl -n aiops-system rollout status deployment/remediation-engine --timeout=240s
          '''
        }
      }
    }

    stage('Smoke test') {
      when { branch 'main' }
      steps { sh 'scripts/ci/smoke_test.sh $GATEWAY_URL' }
      post {
        failure {
          withCredentials([file(credentialsId: 'minikube-kubeconfig', variable: 'KUBECONFIG')]) {
            sh '''
              echo "Smoke test failed - rolling the application back to the previous revision"
              for s in $APP_SERVICES; do kubectl -n aegisops rollout undo deployment/$s; done
              for s in $APP_SERVICES; do kubectl -n aegisops rollout status deployment/$s --timeout=240s; done
            '''
          }
        }
      }
    }
  }

  post {
    success { echo "Deployed ${env.TAG}" }
    failure { echo "Build ${env.TAG} FAILED - see the red stage above" }
  }
}
```

## 6.1 What each stage does, in plain words

| Stage | What happens | Why it matters |
|---|---|---|
| Checkout | Jenkins downloads the commit and computes the tag `abc1234-15` | Every image can be traced back to its commit |
| Tests | The 6 Node test files, 27 AIOps tests and 16 remediation tests run in parallel, each in a clean container | A failure **stops the pipeline**: nothing is built, pushed or deployed |
| Build images | `docker build` for the 8 images; the Node images get `APP_VERSION=<tag>` | The tag appears in every log line, so Kibana and the RCA see the new version |
| Push | `docker login` with the `dockerhub` credential, then `docker push` | The password is never in the code or the build log: Jenkins masks it |
| Deploy application | `kubectl patch` changes each Deployment's image and its `version` label; `rollout status` waits until the new pods are **ready** | Kubernetes does a rolling update: old pods keep serving until new pods pass `/ready` |
| Deploy AIOps engines | Only if their code changed | Avoids needless re-learning of the baselines |
| Smoke test | A real order through the gateway | Proves the new version works end to end. **If it fails: automatic `rollout undo`** |

## 6.2 How this fits with the AIOps platform

* A CI deployment logs `service_started` with the new version, like any release. If the new version is healthy, the AIOps engine sees a version change but no anomaly, so nothing happens.
* If a CI deployment is **bad** and errors start, it is exactly the Phase 5 *faulty release* case. The AIOps engine detects it, the RCA names a `bad_release`, and the remediation engine rolls it back, even if the smoke test happened to pass. CI's smoke test and the AIOps platform are two independent safety nets.

# Step 7 — Create the Jenkins job

Use a **Multibranch Pipeline**: it finds every branch that has a `Jenkinsfile` and makes `when { branch 'main' }` work.

1. Commit the `Jenkinsfile`, `ci/jenkins/Dockerfile`, `scripts/ci/smoke_test.sh`, the six `test/` folders and the `package.json` changes. Push them (via a branch and pull request, or straight to `main` the first time).
2. Jenkins → **New Item** → name `AegisOps` → **Multibranch Pipeline** → OK.
3. *Branch Sources* → **Add source** → **GitHub**.
   * Credentials: `github`
   * Repository HTTPS URL: `https://github.com/<your-user>/AegisOps.git` → *Validate*
4. *Build Configuration*: Mode **by Jenkinsfile**, Script Path `Jenkinsfile`.
5. *Scan Multibranch Pipeline Triggers*: tick *Periodically if not otherwise run*, interval **1 day**. This is only a safety net; the webhook does the real triggering.
6. **Save.** Jenkins scans the repository and starts a build for `main` and for each other branch.

Open the `main` job and the running build. In *Stage View* (or *Pipeline Overview*) every stage should turn green. The first build takes longest (5–15 min): it downloads the `node` and `python` images and all dependencies.

**Check the result:**

```bash
kubectl -n aegisops get deploy -o custom-columns=NAME:.metadata.name,IMAGE:.spec.template.spec.containers[0].image
# every service shows  <you>/aegisops-<service>:<tag>
curl -s http://$(minikube ip):30080/health      # "version":"<tag>"
```

Docker Hub (hub.docker.com → *Repositories*) now lists the eight `aegisops-*` repositories, each with the tag.

# Step 8 — GitHub webhook (automatic trigger)

## 8.1 Give Jenkins a public address with ngrok

```bash
# install (one time)
curl -sSL https://ngrok-agent.s3.amazonaws.com/ngrok.asc | sudo tee /etc/apt/trusted.gpg.d/ngrok.asc >/dev/null
echo "deb https://ngrok-agent.s3.amazonaws.com bookworm main" | sudo tee /etc/apt/sources.list.d/ngrok.list
sudo apt update && sudo apt install ngrok
ngrok config add-authtoken <token from the ngrok dashboard>

# every time you demo (keep this terminal open)
ngrok http 8090
```

ngrok prints a *Forwarding* address such as `https://a1b2-c3d4.ngrok-free.app`. On the free plan it changes every time ngrok restarts, unless you use the one free static domain from the ngrok dashboard (`ngrok http --url=<your-domain> 8090`).

## 8.2 Add the webhook on GitHub

GitHub → your repository → *Settings* → *Webhooks* → **Add webhook**:

| Field | Value |
|---|---|
| Payload URL | `https://<ngrok-address>/github-webhook/` (the trailing slash matters) |
| Content type | `application/json` |
| Which events | *Just the push event* (or also *Pull requests*) |
| Active | ticked |

Save. GitHub sends a *ping*, and *Recent Deliveries* shows a green tick (HTTP 200). From now on a `git push` starts the matching branch's build within a few seconds. You can watch the request arrive in the ngrok terminal (`POST /github-webhook/ 200`).

## 8.3 Fallback without ngrok: polling

If a tunnel is not possible (for example on a college network), change the *Scan Multibranch Pipeline Triggers* interval from Step 7, item 5 to **1 minute**. Jenkins then checks GitHub every minute. This is not a webhook, so say so in the report: it meets the "change triggers Jenkins automatically" output, but with up to a minute's delay.

# Step 9 — Ansible: repeatable environment setup

The plan asks for Ansible for "repeatable environment setup or a clearly scoped infrastructure task". The playbook below rebuilds the whole AegisOps environment on the WSL machine. It runs the project's existing scripts in the right order and checks that each part is up, so after a reboot or on a fresh machine one command brings everything back.

## 9.1 Install Ansible

```bash
sudo apt update && sudo apt install -y ansible      # includes the ansible.posix collection
ansible --version
```

## 9.2 Files

Create this structure under `infrastructure/ansible/`:

```
infrastructure/ansible/
├── inventory.ini
├── site.yml
└── roles/
    ├── prerequisites/tasks/main.yml     packages, Docker, docker group, vm.max_map_count
    ├── observability/tasks/main.yml     ELK up, wait for health, index templates + Kibana views
    ├── kubernetes/tasks/main.yml        minikube, images (first time), deploy, RBAC proof
    └── jenkins/tasks/main.yml           Jenkins image + container on the minikube network
```

**`inventory.ini`**

```ini
[local]
localhost ansible_connection=local ansible_python_interpreter=/usr/bin/python3
```

**`site.yml`**

```yaml
# Repeatable AegisOps environment setup on the WSL2 machine.
#   cd ~/AegisOps/infrastructure/ansible
#   ansible-playbook -i inventory.ini site.yml --ask-become-pass
#   ansible-playbook -i inventory.ini site.yml --tags observability   (one part only)
- name: AegisOps environment
  hosts: local
  vars:
    project_dir: "{{ playbook_dir }}/../.."
    minikube_cpus: 4
    minikube_memory: 4096
  roles:
    - { role: prerequisites, tags: [prerequisites] }
    - { role: observability, tags: [observability] }
    - { role: kubernetes,    tags: [kubernetes] }
    - { role: jenkins,       tags: [jenkins] }
```

**`roles/prerequisites/tasks/main.yml`**

```yaml
- name: Install base packages
  become: true
  ansible.builtin.apt:
    name: [docker.io, docker-compose-v2, python3-venv, python3-pip, curl, jq, conntrack]
    state: present
    update_cache: true
    cache_valid_time: 3600

- name: Docker service is running and enabled
  become: true
  ansible.builtin.systemd:
    name: docker
    state: started
    enabled: true

- name: Current user is in the docker group
  become: true
  ansible.builtin.user:
    name: "{{ ansible_user_id }}"
    groups: docker
    append: true

- name: Kernel setting needed by Elasticsearch (persistent)
  become: true
  ansible.posix.sysctl:
    name: vm.max_map_count
    value: "262144"
    sysctl_file: /etc/sysctl.d/99-elasticsearch.conf
    state: present
```

**`roles/observability/tasks/main.yml`**

```yaml
- name: Start Elasticsearch, Logstash, Filebeat and Kibana
  ansible.builtin.command:
    cmd: docker compose -f docker-compose.logging.yml up -d
    chdir: "{{ project_dir }}"
  register: compose_logging
  changed_when: "'Started' in compose_logging.stderr or 'Created' in compose_logging.stderr"

- name: Wait until Elasticsearch answers
  ansible.builtin.uri:
    url: http://localhost:9200/_cluster/health
    status_code: 200
  register: es_health
  until: es_health.status == 200
  retries: 40
  delay: 5

- name: Wait until Kibana answers (needed for the data views)
  ansible.builtin.uri:
    url: http://localhost:5601/api/status
    status_code: 200
  register: kibana
  until: kibana.status == 200
  retries: 60
  delay: 5

- name: Install index templates and Kibana data views
  ansible.builtin.command:
    cmd: scripts/setup-elasticsearch.sh
    chdir: "{{ project_dir }}"
  changed_when: false
```

**`roles/kubernetes/tasks/main.yml`**

```yaml
- name: Is minikube running?
  ansible.builtin.command: minikube status --format '{{ "{{" }}.Host{{ "}}" }}'
  register: mk
  changed_when: false
  failed_when: false

- name: Start minikube
  ansible.builtin.command: >
    minikube start --driver=docker --cpus={{ minikube_cpus }} --memory={{ minikube_memory }}
  when: mk.stdout != "Running"

- name: Are the AegisOps images already in minikube?
  ansible.builtin.shell: minikube image ls | grep -c 'aegisops/payment-service:1.0.0' || true
  register: images
  changed_when: false

- name: Build the 1.0.0 images and load them into minikube (first time only)
  ansible.builtin.command:
    cmd: scripts/k8s/build-images.sh
    chdir: "{{ project_dir }}"
  when: images.stdout | int == 0

- name: Deploy the application and the AIOps stack
  ansible.builtin.command:
    cmd: scripts/k8s/deploy.sh
    chdir: "{{ project_dir }}"
  changed_when: false

- name: Prove least-privilege RBAC
  ansible.builtin.command:
    cmd: scripts/k8s/verify-rbac.sh
    chdir: "{{ project_dir }}"
  changed_when: false
```

**`roles/jenkins/tasks/main.yml`**

```yaml
- name: Build the Jenkins image (Docker CLI + kubectl inside)
  ansible.builtin.command:
    cmd: docker build -t aegisops-jenkins ci/jenkins
    chdir: "{{ project_dir }}"
  changed_when: false

- name: Is the Jenkins container present?
  ansible.builtin.command: docker ps -a --filter name=^jenkins$ --format '{{ "{{" }}.Names{{ "}}" }}'
  register: jenkins_ps
  changed_when: false

- name: Group id of the Docker socket
  ansible.builtin.stat:
    path: /var/run/docker.sock
  register: sock

- name: Run Jenkins on port 8090, attached to the minikube network
  ansible.builtin.command: >
    docker run -d --name jenkins --restart unless-stopped
    -p 8090:8080 -p 50000:50000
    -v jenkins_home:/var/jenkins_home
    -v /var/run/docker.sock:/var/run/docker.sock
    --group-add {{ sock.stat.gid }}
    --network minikube
    aegisops-jenkins
  when: jenkins_ps.stdout != "jenkins"

- name: Make sure Jenkins is started
  ansible.builtin.command: docker start jenkins
  changed_when: false
```

## 9.3 Run it

```bash
cd ~/AegisOps/infrastructure/ansible
ansible-playbook -i inventory.ini site.yml --syntax-check          # quick check
ansible-playbook -i inventory.ini site.yml --ask-become-pass       # everything (sudo password once)
ansible-playbook -i inventory.ini site.yml --tags kubernetes       # just one role
```

At the end, the *PLAY RECAP* line should show `failed=0`. Run it a second time: it should finish quickly with almost everything `ok`, which shows it is **repeatable**. The `{{ "{{" }}` in two tasks is deliberate: it passes a literal `{{ }}` to the `minikube` and `docker` format options instead of letting Ansible interpret it.

<div class="note"><p>If the playbook just added you to the <code>docker</code> group (first run on a fresh machine), close and reopen the Ubuntu terminal before running it again.</p></div>

# Step 10 — Logs and Kibana after a deployment

Nothing new has to be built for this step: the Filebeat DaemonSet in the cluster already ships every pod's logs to the host Logstash, which writes them to `aiops-logs-v2-*`. Check after a pipeline run:

1. Start Kibana if it is stopped: `docker start aiops-kibana`. Open `http://localhost:5601`.
2. *Discover* → data view **AegisOps application logs** → time range *Last 15 minutes*.
3. Filter `app.version : "<your tag>"`. The new pods' requests appear, including the `service_started` events of the rollout.
4. Filter `app.event_type : "service_started"` to see each rollout as a list of versions over time. This is the same evidence the RCA uses.
5. The data views **AegisOps incidents** and **AegisOps remediation audit** show what the AIOps platform did. After a successful CI deploy there is normally nothing new there.

If the data views are missing (for example Kibana was not running when they were created), run `scripts/setup-elasticsearch.sh` again.

# Step 11 — Demonstrations

## 11.1 Completion gate: one code change from commit to Kubernetes

**1. Make a small visible change.** For example, in `services/product-service/src/controllers/product.controller.js` change a log message, or add a field to a response.

**2. Commit it on a branch and push:**

```bash
git switch -c demo/visible-change
git commit -am "Product service: small visible change"
git push -u origin demo/visible-change
```

The webhook triggers Jenkins. The branch build runs **only the tests** (green).

**3. Open a pull request on GitHub and merge it.** The push to `main` makes Jenkins run **all stages**.

**4. Show the evidence:**

* Jenkins: all stages green, build name `#N <tag>`
* Docker Hub: the new tag
* `kubectl -n aegisops rollout history deployment/product-service`: a new revision
* `kubectl -n aegisops get pods -L version`: the new version label
* the smoke test output in the Jenkins log
* Kibana: the new `app.version`

## 11.2 Failed tests block deployment

1. On a branch, break a test on purpose, for example in `services/user-service/test/health.test.js` change `200` to `201`.
2. Merge to `main`, or push straight to `main` for the demo. Jenkins: the *Tests* stage turns **red** and *Build*, *Push* and *Deploy* are **skipped**.
3. Show that Docker Hub has **no** new tag and `kubectl get deploy` still shows the old image.
4. Revert the change (`git revert HEAD && git push`). The next build is green again.

## 11.3 Full AIOps demonstration (the plan's "integrated demonstration")

The Phase 5 runner does the whole loop automatically and writes a report:

```bash
cd ~/AegisOps
python3 scripts/k8s/run_scenarios.py faulty_release --reps 1 --report-name demo
```

It: (1) checks the system is healthy, (2) deploys the faulty payment release `2.0.0-faulty`, (3) the AIOps engine detects the error burst, (4) the RCA names `payment-service`, `bad_release`, (5) the remediation engine rolls back, (6) verification sees healthy error rates and closes the incident. Show the AIOps dashboard (`http://<minikube-ip>:30800`), the remediation audit (`curl http://<minikube-ip>:30801/audit`) and the report `infrastructure/k8s/reports/demo.md`.

<div class="note"><p><b>Before running the Phase 5 scenarios after CI has deployed:</b> the runner's last check expects payment-service to be back on image <code>…:1.0.0</code> after the rollback. Once CI has deployed its own tag, the rollback correctly returns to <b>that</b> tag, so that one check would report FAIL even though the rollback worked. Before a scenario demo, reset payment-service with
<code>kubectl -n aegisops set image deployment/payment-service payment-service=aegisops/payment-service:1.0.0</code>
and wait about 8 minutes, so the engine sees a stable baseline. The runner's <code>--warmup</code> does this wait anyway.</p></div>

You can also do the loop by hand, step by step, for a live presentation:

```bash
IP=$(minikube ip)
python3 scripts/traffic_generator.py --base-url http://$IP:30080 --rps 5 --duration 1200 &   # normal workflow
kubectl -n aegisops set image deployment/payment-service payment-service=aegisops/payment-service:2.0.0-faulty
# watch http://$IP:30800 : anomaly (~15-40 s) -> incident -> RCA bad_release -> rollback -> resolved
curl -s http://$IP:30801/audit | python3 -m json.tool | tail -40
```

# Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Jenkins: `permission denied ... /var/run/docker.sock` | The container was started without `--group-add $(stat -c %g /var/run/docker.sock)`. Remove it (`docker rm -f jenkins`) and start it again; the volume keeps your settings. |
| Test stages: `Invalid agent type "docker"` | The **Docker Pipeline** plugin is missing (Step 4.3, item 4). |
| `kubectl`: `Unable to connect to the server` / timeout | Jenkins is not on the minikube network: `docker network connect minikube jenkins`. Or the kubeconfig still says `127.0.0.1` (Step 5). |
| `x509: certificate is valid for ..., not ...` | Use exactly `https://<minikube ip>:8443` in the kubeconfig |
| Pods stay in `ErrImagePull` | The Docker Hub repository is private, or the user name in `DOCKERHUB_USER` is wrong. Make the repositories public or add an `imagePullSecret`. Check with `docker pull <image>` in WSL. |
| `when { branch 'main' }` stages always skipped | The job is a plain *Pipeline*, not a *Multibranch Pipeline* (Step 7) |
| Webhook delivery shows 403/404 | The payload URL must end with `/github-webhook/`. If ngrok restarted, its address changed: update the webhook. |
| Webhook OK but no build | In a multibranch job the branch must contain a `Jenkinsfile`. Look at *Scan Multibranch Pipeline Log*. |
| Smoke test fails right after deploy | Postgres or a service is still starting. `kubectl -n aegisops get pods`. The pipeline has already rolled back; re-run the build. |
| Ansible `sysctl` module not found | You installed `ansible-core` instead of `ansible`. Run `ansible-galaxy collection install ansible.posix`. |
| WSL slow or out of memory during builds | Jenkins (~1 GB), minikube (4 GB) and ELK together are heavy. Stop the compose app containers (`docker compose -f docker-compose.yml stop`). They are not needed while minikube runs the app. |

# Completion checklist

Tick each item. These are the plan's expected outputs for Phase 6.

| # | Check | How to show it |
|---|---|---|
| 1 | Code and infrastructure definitions are in GitHub, with branches | GitHub: commits, branches, a merged pull request |
| 2 | A GitHub change triggers Jenkins automatically | Webhook *Recent Deliveries* = 200; a build started by the push |
| 3 | Tests run before images are published; failed tests block deployment | Step 11.2: red *Tests*, skipped *Push*/*Deploy* |
| 4 | Images are built, tagged and pushed to Docker Hub | Docker Hub tags `<sha>-<build>` |
| 5 | Kubernetes receives the new version and reports rollout status | Jenkins log `successfully rolled out`; `kubectl rollout history` |
| 6 | Smoke test after deployment, with automatic rollback | Jenkins log of *Smoke test* (4 `ok` lines) |
| 7 | Ansible sets up the environment repeatably | Two runs of `site.yml`, both `failed=0` |
| 8 | Logs and events remain searchable in Kibana | Discover filtered by `app.version : "<tag>"` |
| 9 | Integrated demonstration | Step 11.3 report: detect → RCA → rollback → verified |
| 10 | **Completion gate**: GitHub commit → Jenkins → Kubernetes | Step 11.1 |

When all ten are ticked, record the evidence (screenshots of Jenkins, Docker Hub, GitHub webhook deliveries and Kibana) and add a short *Phase 6 results* section to the project report.
