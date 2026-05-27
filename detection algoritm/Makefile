CXX ?= g++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -pedantic
ALSA_CFLAGS := $(shell pkg-config --cflags alsa 2>/dev/null)
ALSA_LIBS := $(shell pkg-config --libs alsa 2>/dev/null)

ifneq ($(strip $(ALSA_LIBS)),)
CPPFLAGS += -DHAVE_ALSA $(ALSA_CFLAGS)
LDLIBS += $(ALSA_LIBS)
endif

TARGET := pitch_detector
SRC := src/pitch_detector.cpp

.PHONY: all clean

all: $(TARGET)

$(TARGET): $(SRC)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -o $@ $< $(LDLIBS)

clean:
	rm -f $(TARGET) results.csv
