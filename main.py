import argparse
import os
from pathlib import Path

from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv()


# Neo4J credential
NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD")

if not NEO4J_PASSWORD:
    raise RuntimeError("Missing NEO4J_PASSWORD in .env")


def norm(p: Path) -> str:
    return os.path.normpath(os.path.abspath(str(p)))


def cypher_create_constraints(tx):
    tx.run(
        """
        CREATE CONSTRAINT folder_path IF NOT EXISTS
        FOR (d:Folder) REQUIRE d.path IS UNIQUE
        """
    )
    tx.run(
        """
        CREATE CONSTRAINT file_path IF NOT EXISTS
        FOR (f:File) REQUIRE f.path IS UNIQUE
        """
    )
    tx.run(
        """
        CREATE INDEX file_ext IF NOT EXISTS
        FOR (f:File) ON (f.ext)
        """
    )


def upsert_folder(tx, path: str, name: str):
    tx.run(
        """
        MERGE (d:Folder {path:$path})
        SET d.name = $name
        """,
        path=path,
        name=name,
    )


def upsert_file(tx, path: str, name: str, ext: str, size: int, mtime: int):
    tx.run(
        """
        MERGE (f:File {path:$path})
        SET f.name=$name, f.ext= $ext, f.size = $size, f.mtime = $mtime
        """,
        path=path,
        name=name,
        ext=ext,
        size=size,
        mtime=mtime,
    )


def link_contains(tx, parent_path: str, child_path: str, child_label: str):
    tx.run(
        f"""
        MATCH (p:Folder {{path:$pp}})
        MATCH (c:{child_label} {{path:$cp}})
        MERGE (p)-[:CONTAINS]->(c)
        """,
        pp=parent_path,
        cp=child_path,
    )


def delete_previous(tx):
    tx.run(
        """
        MATCH (n) 
        DETACH DELETE n;
        """
    )


def main(reset=False, max_files=0, ignore_dirs=None, root=None):
    if root is None:
        raise ValueError("root must be provided (e.g. pass --root)")
    root = Path(root)
    ignore_dirs = ignore_dirs or []
    ignore_set = {d.lower() for d in ignore_dirs}
    driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    files_done = 0
    # 0 => no limit
    max_files = float("inf") if max_files == 0 else max_files

    with driver:
        with driver.session() as s:
            # constraint idemponent
            s.execute_write(cypher_create_constraints)
            if reset:
                # start by removing previosdatabase
                s.execute_write(delete_previous)

            # create root folder
            root_path = norm(root)
            s.execute_write(upsert_folder, root_path, root.name)

            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d.lower() not in ignore_set]
                d = Path(dirpath)
                d_path = norm(d)

                # upsert current folder
                s.execute_write(upsert_folder, d_path, d.name if d.name else d_path)

                # subfolder(link + node)
                for sub in dirnames:
                    subp = d / sub
                    sub_path = norm(subp)
                    s.execute_write(upsert_folder, sub_path, subp.name)
                    s.execute_write(link_contains, d_path, sub_path, "Folder")

                # files max n
                for fn in filenames:
                    if files_done >= max_files:
                        continue

                    fp = d / fn
                    try:
                        st = fp.stat()
                    except OSError:
                        continue

                    ext = fp.suffix.lower().lstrip(".")
                    s.execute_write(
                        upsert_file,
                        norm(fp),
                        fp.name,
                        ext,
                        int(st.st_size),
                        int(st.st_mtime),
                    )
                    s.execute_write(link_contains, d_path, norm(fp), "File")

                    files_done += 1

    print(f"Done: Indexed {files_done} files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--reset", action="store_true", help="Delete previous graph data"
    )
    parser.add_argument(
        "--max_files", type=int, default=0, help="Max files to index(0 = no limit)"
    )
    parser.add_argument(
        "--root",
        type=str,
        default=str(Path(os.path.expanduser("~")) / "OneDrive" / "Desktop"),
    )
    parser.add_argument(
        "--ignore",
        type=str,
        default=".git,node_modules,__pycache__,.venv,venv",
        help="Comma-separated dirnames to skip",
    )
    args = parser.parse_args()
    main(
        reset=args.reset,
        max_files=args.max_files,
        ignore_dirs=args.ignore.split(","),
        root=args.root,
    )
