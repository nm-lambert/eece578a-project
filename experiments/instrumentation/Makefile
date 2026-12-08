CXX := clang++
LLVM_CXXFLAGS := $(shell llvm-config --cxxflags)

all: libExpInstr.so exp_runtime.o

libExpInstr.so: ExpInstrPass.cpp
	$(CXX) -O3 -shared -fPIC $(LLVM_CXXFLAGS) $< -o $@

exp_runtime.o: exp_runtime.cpp
	$(CXX) -O3 -c $< -o $@

clean:
	rm -f libExpInstr.so exp_runtime.o

.PHONY: all clean
