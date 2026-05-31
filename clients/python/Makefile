.PHONY: protos clean test

PROTO_OUT := src/aegis_client/proto
LOCKS_PROTO := ../../locks-api/src/main/proto/locks.proto
KV_PROTO := ../../kv-api/src/main/proto/kv.proto
PROTO_DIRS := -I ../../locks-api/src/main/proto -I ../../kv-api/src/main/proto

protos:
	@mkdir -p $(PROTO_OUT)
	@python3 -m grpc_tools.protoc \
		$(PROTO_DIRS) \
		--python_out=$(PROTO_OUT) \
		--grpc_python_out=$(PROTO_OUT) \
		$(LOCKS_PROTO) $(KV_PROTO)
	@touch $(PROTO_OUT)/__init__.py
	@echo "generated stubs in $(PROTO_OUT)"
	@# grpc_tools generates absolute imports (e.g. `import locks_pb2`); rewrite
	@# them to package-relative imports so the stubs are importable as
	@# `aegis_client.proto.locks_pb2`.
	@for f in $(PROTO_OUT)/*_grpc.py; do \
		sed -i.bak \
			-e 's/^import locks_pb2/from . import locks_pb2/' \
			-e 's/^import kv_pb2/from . import kv_pb2/' \
			"$$f" && rm "$$f.bak"; \
	done

test: protos
	pytest -q

clean:
	rm -rf $(PROTO_OUT)/*_pb2*.py
