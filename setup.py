import setuptools

with open("README-EN.md", encoding="utf-8") as rm:
    long_description = rm.read()

setuptools.setup(
    name="3dsdrop",
    version="2.2.1",
    author="GarliCat",
    author_email="phoenixkaze@live.com",
    description="3dsDrop: 3DS FTP file manager and FBI remote install local web console",
    long_description=long_description,
    long_description_content_type="text/markdown",
    url="https://github.com/zbqcheater/3dsDrop",
    packages=setuptools.find_packages(),
    py_modules=["app"],
    include_package_data=True,
    package_data={
        "dsdrop.web": ["static/*"],
        "dsdrop": ["internationalization/*.json"],
    },
    python_requires=">=3.10",
    entry_points={
        "console_scripts": [
            "3dsdrop=app:main",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
        "Operating System :: OS Independent",
    ],
)
