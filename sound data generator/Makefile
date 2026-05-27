.PHONY: all clean run-example

all:
	python3 -m py_compile generate_dataset.py
	python3 -m py_compile prepare_external_melody.py

run-example:
	python3 generate_dataset.py --name example --events 40 --bpm 100 --seed 7 --out-dir .

clean:
	rm -rf midi audio manifests __pycache__
