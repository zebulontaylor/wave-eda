OUT ?= ../../build/surfing
CXXFLAGS ?= -O3 -std=c++17 -Wall -Wextra -Wpedantic -ffp-contract=off

.PHONY: native
native: $(OUT)/pulses.so

$(OUT)/pulses.so: pulses.cpp pulses.hpp
	mkdir -p $(@D)
	$(CXX) $(CXXFLAGS) -fPIC -shared $< -o $@.$$$$ && mv $@.$$$$ $@
