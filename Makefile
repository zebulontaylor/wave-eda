GPURTL ?= ../../GPURTL
MAPPED_BUILD ?= ../wave-physical/build
MAPPED_DESIGNS ?= dot4 sll parity
MAPPED_OUT ?= build/frontend

.PHONY: check regions mapped-regions replay surfing-tests
check: surfing-tests
	python3 -B -m unittest discover -s timing
	python3 -B -m unittest discover -s calibration
	python3 -B -m unittest discover -s balance
	python3 -B -m unittest discover -s frontend
	python3 -B -m unittest discover -s replay
	python3 -B -m unittest discover -s width -t .
	python3 -B -m unittest discover -s variation

# Pass module paths so tests can use package-relative imports in surfing.gpu.
surfing-tests:
	@if command -v "$(firstword $(CXX))" >/dev/null; then $(MAKE) -C surfing/native; fi
	python3 -B -m unittest $(wildcard surfing/test*.py surfing/*/test*.py surfing/*/*/test*.py)

regions:
	python3 frontend/check_wave.py frontend/dot4.json ../wave-array/rtl/dot4.sv
	python3 frontend/check_wave.py frontend/dot4csa.json ../wave-array/rtl/dot4csa.sv
	python3 frontend/check_wave.py frontend/dot4compact.json ../wave-array/rtl/dot4compact.sv
	python3 frontend/check_wave.py frontend/small_hd.json ../wave-array/rtl/small_hd.sv
	python3 frontend/check_wave.py frontend/tiled.json ../wave-array/rtl/dot4.sv ../wave-array/rtl/tiled.sv
	python3 frontend/check_wave.py --merge frontend/tiledcsa.json ../wave-array/rtl/dot4csa.sv ../wave-array/rtl/tiledcsa.sv
	python3 frontend/check_wave.py --merge frontend/tiledcompact.json ../wave-array/rtl/dot4compact.sv ../wave-array/rtl/tiledcompact.sv
	python3 frontend/check_wave.py frontend/sll.json ../wave-rv32/rtl/sll.sv
	python3 frontend/check_wave.py frontend/parity.json ../wave-array/rtl/parity.sv

mapped-regions:
	mkdir -p "$(MAPPED_OUT)"
	set -e; for design in $(MAPPED_DESIGNS); do \
		python3 frontend/check_wave.py "frontend/$$design.json" \
			--mapped "$(MAPPED_BUILD)/$${design}_wave/mapped.json" \
			--out "$(MAPPED_OUT)/$${design}_wave.json"; \
	done

replay:
	bash replay/check.sh "$(GPURTL)"
