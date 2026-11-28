from v_web.main import app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("v_web.main:app", reload=True)
