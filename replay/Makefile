OUT ?= ../build/continuous
NVCC ?= nvcc
CUDA_ARCH ?= native
CXXFLAGS ?= -O3 -Wall -Wextra -std=c++17
.PHONY: cpu cuda
cpu: $(OUT)/cpu.so
cuda: cpu $(OUT)/cuda.so

$(OUT):
	mkdir -p $@

$(OUT)/cpu.so: cpu.cpp engine.hpp | $(OUT)
	$(CXX) $(CXXFLAGS) -pthread -fPIC -shared $< -o $@

$(OUT)/cuda.so: cuda.cu engine.hpp | $(OUT)
	$(NVCC) -std=c++17 -O3 -arch=$(CUDA_ARCH) -Xcompiler=-fPIC --shared $< -o $@
