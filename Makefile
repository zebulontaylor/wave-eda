GPURTL ?= ../../GPURTL

.PHONY: check regions replay
check:
	python3 -B -m unittest discover -s timing
	python3 -B -m unittest discover -s frontend
	python3 -B -m unittest discover -s replay

regions:
	python3 frontend/check_wave.py frontend/dot4.json ../wave-array/rtl/dot4.sv
	python3 frontend/check_wave.py frontend/sll.json ../wave-rv32/rtl/sll.sv
	python3 frontend/check_wave.py frontend/parity.json ../wave-array/rtl/parity.sv

replay:
	bash replay/check.sh "$(GPURTL)"
