OUT ?= ../../build/surfing/gpu
NVCC ?= nvcc
ARCH ?= sm_89
NVCCFLAGS ?= -O3 -std=c++17 --fmad=false -Xcompiler=-fPIC,-Wall,-Wextra

.PHONY: cuda
cuda: $(OUT)/surfing.so

$(OUT)/surfing.so: replay.cu ../native/pulses.hpp
	mkdir -p $(@D)
	$(NVCC) $(NVCCFLAGS) -arch=$(ARCH) -shared $< -o $@.$$$$ && mv $@.$$$$ $@
