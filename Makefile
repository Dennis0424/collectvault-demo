SUPABASE := npx --yes supabase@3.5.0
LOCAL_NETWORK := collectvault-phase1-local
UNUSED_SERVICES := realtime,imgproxy,postgres-meta,studio,edge-runtime,logflare,vector,supavisor

.PHONY: services services-stop media-worker
services: supabase/signing_keys.json
	@docker network inspect $(LOCAL_NETWORK) >/dev/null 2>&1 || docker network create --opt com.docker.network.bridge.host_binding_ipv4=127.0.0.1 $(LOCAL_NETWORK) >/dev/null
	@COLLECTVAULT_DOCKER="$$(command -v docker)" PATH="$(CURDIR)/scripts/loopback-docker:$$PATH" $(SUPABASE) start --network-id $(LOCAL_NETWORK) --exclude $(UNUSED_SERVICES) >/dev/null
	@python3 scripts/check-local-ports.py
	@$(SUPABASE) status -o json | python3 scripts/local-photo-bucket.py

services-stop:
	@$(SUPABASE) stop

media-worker:
	@cd backend && (if test -f .local/backend.env; then set -a; . .local/backend.env; set +a; fi; \
		unset COLLECTVAULT_MIGRATION_DATABASE_URL; exec .venv/bin/python -u ../scripts/local-media-worker.py)

supabase/signing_keys.json:
	@python3 scripts/local-signing-key.py "$@" $(SUPABASE)
