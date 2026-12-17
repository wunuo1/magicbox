from ws2812b import WS2812B
import argparse
import signal

def signal_handler(signal, frame):
    sys.exit(0)

def main():
    strip = WS2812B(num_leds=4)
    parser = argparse.ArgumentParser()
    parser.add_argument("--startup_phase")
    args = parser.parse_args()
    if (args.startup_phase != None):
        for i in range(int(args.startup_phase)):
            strip.set_pixel(i, 255, 225, 255)
    

if __name__=='__main__':
    signal.signal(signal.SIGINT, signal_handler)
    main()