OUT = ../../build/pareto

$(OUT)/phase.so: phase.cpp
	mkdir -p $(OUT)
	$(CXX) -std=c++17 -Wall -Wextra -Werror -O3 -fPIC -shared $< -o $@
