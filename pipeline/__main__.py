from pipeline.run import main

if __name__ == "__main__":
    #this line runs
    print("I am working on this line")

    #pipeline fails
    raise SystemExit(main())


