
// AegisOps CI/CD Pipeline
// Test every branch; build, publish, deploy and smoke-test main.

pipeline {
    agent any

    options {
        timestamps()
        disableConcurrentBuilds()
        buildDiscarder(logRotator(numToKeepStr: '20'))
    }

    environment {
        DOCKERHUB_USER = 'sudhirkh4'

        APP_SERVICES = 'api-gateway user-service product-service order-service payment-service notification-service'

        // Replace this with your actual Minikube IP.
        GATEWAY_URL = 'http://192.168.49.2:30080'
    }

    stages {

        // --------------------------------------------------
        // 1. CHECKOUT
        // --------------------------------------------------

        stage('Checkout') {
            steps {
                checkout scm

                script {
                    env.TAG = sh(
                        script: 'git rev-parse --short=7 HEAD',
                        returnStdout: true
                    ).trim() + "-${env.BUILD_NUMBER}"

                    currentBuild.displayName = "#${env.BUILD_NUMBER} ${env.TAG}"
                }
            }
        }

        // --------------------------------------------------
        // 2. TESTS - RUN IN PARALLEL
        // --------------------------------------------------

        stage('Tests') {
            parallel {

                stage('Node services') {
                    agent {
                        docker {
                            image 'node:22-alpine'
                            reuseNode true
                        }
                    }

                    environment {
                        npm_config_cache = "${WORKSPACE}/.npm-cache"
                    }

                    steps {
                        sh '''
                            set -e

                            for s in $APP_SERVICES; do
                                echo "========== Testing $s =========="

                                (
                                    cd services/$s
                                    npm ci --no-audit --no-fund
                                    npm test
                                )
                            done
                        '''
                    }
                }

                stage('AIOps engine') {
                    agent {
                        docker {
                            image 'python:3.11-slim'
                            reuseNode true
                        }
                    }

                    steps {
                        sh '''
                            set -e

                            mkdir -p reports

                            python -m venv /tmp/venv

                            /tmp/venv/bin/pip install \
                                --no-cache-dir -q \
                                -r services/anomaly-detection/requirements.txt

                            cd services/anomaly-detection

                            /tmp/venv/bin/python -m pytest \
                                -q tests \
                                -p no:cacheprovider \
                                --junitxml=../../reports/aiops-engine.xml
                        '''
                    }
                }

                stage('Remediation engine') {
                    agent {
                        docker {
                            image 'python:3.11-slim'
                            reuseNode true
                        }
                    }

                    steps {
                        sh '''
                            set -e

                            mkdir -p reports

                            python -m venv /tmp/venv

                            /tmp/venv/bin/pip install \
                                --no-cache-dir -q \
                                -r services/remediation-engine/requirements.txt

                            cd services/remediation-engine

                            /tmp/venv/bin/python -m pytest \
                                -q tests \
                                -p no:cacheprovider \
                                --junitxml=../../reports/remediation-engine.xml
                        '''
                    }
                }
            }

            post {
                always {
                    junit allowEmptyResults: true,
                          testResults: 'reports/*.xml'
                }
            }
        }

        // --------------------------------------------------
        // 3. BUILD EIGHT DOCKER IMAGES
        // --------------------------------------------------

        stage('Build images') {
            when {
                branch 'main'
            }

            steps {
                sh '''
                    set -e

                    # Synchronize the shared observability module.
                    scripts/sync-shared.sh

                    # Build six Node.js service images.
                    for s in $APP_SERVICES; do
                        echo "Building $s"

                        docker build \
                            -t $DOCKERHUB_USER/aegisops-$s:$TAG \
                            --build-arg APP_VERSION=$TAG \
                            services/$s
                    done

                    # Build AIOps engine.
                    docker build \
                        -t $DOCKERHUB_USER/aegisops-aiops-engine:$TAG \
                        services/anomaly-detection

                    # Build remediation engine.
                    docker build \
                        -t $DOCKERHUB_USER/aegisops-remediation-engine:$TAG \
                        services/remediation-engine
                '''
            }
        }

        // --------------------------------------------------
        // 4. PUSH IMAGES TO DOCKER HUB
        // --------------------------------------------------

        stage('Push to Docker Hub') {
            when {
                branch 'main'
            }

            steps {
                withCredentials([
                    usernamePassword(
                        credentialsId: 'dockerhub',
                        usernameVariable: 'DH_USER',
                        passwordVariable: 'DH_TOKEN'
                    )
                ]) {
                    sh '''
                        set -e

                        echo "$DH_TOKEN" | docker login \
                            -u "$DH_USER" \
                            --password-stdin

                        for s in $APP_SERVICES aiops-engine remediation-engine; do
                            docker push $DOCKERHUB_USER/aegisops-$s:$TAG
                        done
                    '''
                }
            }

            post {
                always {
                    sh 'docker logout || true'
                }
            }
        }

        // --------------------------------------------------
        // 5. DEPLOY SIX APPLICATION SERVICES
        // --------------------------------------------------

        stage('Deploy application') {
            when {
                branch 'main'
            }

            steps {
                withCredentials([
                    file(
                        credentialsId: 'minikube-kubeconfig',
                        variable: 'KUBECONFIG'
                    )
                ]) {
                    sh '''
                        set -e

                        # Update each deployment's image and version label.
                        for s in $APP_SERVICES; do

                            echo "Deploying $s"

                            kubectl -n aegisops patch deployment $s -p \
                                "{\\"spec\\":{\\"template\\":{\\"metadata\\":{\\"labels\\":{\\"version\\":\\"$TAG\\"}},\\"spec\\":{\\"containers\\":[{\\"name\\":\\"$s\\",\\"image\\":\\"$DOCKERHUB_USER/aegisops-$s:$TAG\\"}]}}}}"

                        done

                        # Wait for all six rolling updates to complete.
                        for s in $APP_SERVICES; do

                            kubectl -n aegisops rollout status \
                                deployment/$s \
                                --timeout=240s

                        done
                    '''
                }
            }
        }

        // --------------------------------------------------
        // 6. DEPLOY AIOPS ENGINES ONLY WHEN THEIR CODE CHANGES
        // --------------------------------------------------

        stage('Deploy AIOps engines') {

            when {
                allOf {
                    branch 'main'

                    anyOf {
                        changeset 'services/anomaly-detection/**'
                        changeset 'services/remediation-engine/**'
                    }
                }
            }

            steps {
                withCredentials([
                    file(
                        credentialsId: 'minikube-kubeconfig',
                        variable: 'KUBECONFIG'
                    )
                ]) {
                    sh '''
                        set -e

                        kubectl -n aiops-system set image \
                            deployment/aiops-engine \
                            aiops-engine=$DOCKERHUB_USER/aegisops-aiops-engine:$TAG

                        kubectl -n aiops-system set image \
                            deployment/remediation-engine \
                            remediation-engine=$DOCKERHUB_USER/aegisops-remediation-engine:$TAG

                        kubectl -n aiops-system rollout status \
                            deployment/aiops-engine \
                            --timeout=240s

                        kubectl -n aiops-system rollout status \
                            deployment/remediation-engine \
                            --timeout=240s
                    '''
                }
            }
        }

        // --------------------------------------------------
        // 7. POST-DEPLOYMENT SMOKE TEST
        // --------------------------------------------------

        stage('Smoke test') {
            when {
                branch 'main'
            }

            steps {
                sh 'scripts/ci/smoke_test.sh $GATEWAY_URL'
            }

            post {
                failure {
                    withCredentials([
                        file(
                            credentialsId: 'minikube-kubeconfig',
                            variable: 'KUBECONFIG'
                        )
                    ]) {
                        sh '''
                            echo "Smoke test failed."
                            echo "Rolling back application deployments."

                            for s in $APP_SERVICES; do
                                kubectl -n aegisops rollout undo deployment/$s
                            done

                            for s in $APP_SERVICES; do
                                kubectl -n aegisops rollout status \
                                    deployment/$s \
                                    --timeout=240s
                            done
                        '''
                    }
                }
            }
        }
    }

    // --------------------------------------------------
    // PIPELINE RESULT
    // --------------------------------------------------

    post {
        success {
            echo "AegisOps successfully deployed: ${env.TAG}"
        }

        failure {
            echo "Build ${env.TAG} FAILED - check the failed pipeline stage."
        }
    }
}

