import sys

from udemy_downloader.main import main

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[udemy-downloader] INFO: Interrupted by user, exiting.")
        sys.exit(0)
