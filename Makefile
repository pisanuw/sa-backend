# Usage: make test | make run | make migrate | make migration m="add foo column" | make migration-status | make image | make deploy-image
VENV := .venv
PYTHON := $(VENV)/bin/python
FLASK := $(VENV)/bin/flask
export FLASK_APP := backend.app_factory:create_app

test:               ## run the unit tests
	$(PYTHON) -m unittest discover -s tests

run:                ## start the dev server on http://localhost:4999
	$(PYTHON) -m backend.app

migrate:            ## apply pending migrations to DATABASE_URL
	$(FLASK) db upgrade

migration:          ## autogenerate a migration from model changes (review it!)
	$(FLASK) db migrate -m "$(m)"

migration-status:   ## current revision and drift check
	$(FLASK) db current
	$(FLASK) db check

purge-job-images:   ## remove uploaded images stored in the jobs table (make purge-job-images DRY=1 to preview)
	$(FLASK) purge-job-images $(if $(DRY),--dry-run,)

# Build and deploy the container with cached layers (see cloudbuild.yaml). Run from a clean checkout of main.
GCP_PROJECT ?= accessflow-496218
GCP_REGION ?= us-west1
IMAGE_TAG ?= $(shell git rev-parse --short HEAD)
IMAGE_URL = $(GCP_REGION)-docker.pkg.dev/$(GCP_PROJECT)/cloud-run-source-deploy/accessflow-backend:$(IMAGE_TAG)

image:              ## build and push the image in Cloud Build, with layer caching
	@test -z "$$(git status --porcelain)" || { echo "Uncommitted changes would be built. Use a clean checkout of main."; exit 1; }
	gcloud builds submit --project $(GCP_PROJECT) --config cloudbuild.yaml --substitutions _TAG=$(IMAGE_TAG) .

deploy-image:       ## deploy that image: make deploy-image SERVICE=accessflow-backend-staging (or accessflow-backend)
	@test -n "$(SERVICE)" || { echo "Set SERVICE=accessflow-backend-staging or SERVICE=accessflow-backend"; exit 1; }
	gcloud run deploy $(SERVICE) --project $(GCP_PROJECT) --region $(GCP_REGION) --image $(IMAGE_URL)
