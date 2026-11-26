DOCKER ?= docker compose

init:
	python3 ./do.py

prepare:
	python3 ./do.py

up:
	$(DOCKER) up --build

up-d:
	$(DOCKER) up -d --build

bootstrap:
	$(DOCKER) up bootstrap

build:
	$(DOCKER) build

down:
	$(DOCKER) down

reset:
	$(DOCKER) down -v --remove-orphans

logs:
	$(DOCKER) logs -f

ps:
	$(DOCKER) ps

shell:
	$(DOCKER) exec web python manage.py shell

check:
	$(DOCKER) exec -T web python manage.py check

migrate:
	$(DOCKER) exec -T web python manage.py migrate

makemigrations:
	$(DOCKER) exec -T web python manage.py makemigrations

createsuperuser:
	$(DOCKER) exec web python manage.py createsuperuser

test:
	$(DOCKER) exec -T web sh -lc "cd /app && pytest"

lint:
	$(DOCKER) exec -T web sh -lc "cd /app && ruff check src scripts do.py"

tailwind-build:
	$(DOCKER) exec -T web python manage.py tailwind build --force
