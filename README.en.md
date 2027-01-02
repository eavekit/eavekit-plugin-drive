<img src="docs/banner.svg" width="100%" alt="Drive: a permanent home for your files">

# Drive

[简体中文](README.md) | English

[![Version](https://img.shields.io/github/v/release/eavekit/eavekit-plugin-drive?label=Version)](https://github.com/eavekit/eavekit-plugin-drive/releases/latest)
[![Tests](https://img.shields.io/github/actions/workflow/status/eavekit/eavekit-plugin-drive/check.yml?event=pull_request&label=Tests)](https://github.com/eavekit/eavekit-plugin-drive/actions/workflows/check.yml)
[![Framework](https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-drive%2Fmain%2Fpyproject.toml&search=eavekit%3E%3D%28%5B0-9.%5D%2B%29&replace=%E2%89%A5%20$1&label=Framework&color=blue)](https://github.com/eavekit/eavekit/releases)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-drive%2Fmain%2Fpyproject.toml&label=Python)](https://www.python.org/downloads/)
[![License](https://img.shields.io/github/license/eavekit/eavekit-plugin-drive?label=License)](LICENSE)

File storage with folders, instant upload, version history, trash, previews and search.

## What it does

- Manage folders and files, with uploads, instant upload, version history, trash, previews and online editing.
- Search by file name, content and pinyin.
- Available in Simplified Chinese and English.

It doesn't come with a complete page (only the simple one in the example), preview Word or Excel online, or sync with other storage services.

`examples/site.py` and `examples/site.html` are an example you can run as it is. How to run it is described at the top of the files.

## Install and turn on

```bash
pip install vendor/*.whl
pip install 'eavekit-drive[pinyin]'   # download the packages from Releases
```

```python
kit = Kit(Site(), [DrivePlugin()])    # all arguments are optional
```

There's no separate switch to stop using it. Remove the plugin from the list and restart.

### Customize access and storage

Subclass `DriveHost` and pass it as the first argument to change who can open what and where files are stored. The second argument is the queue for background work. Without it, `LocalQueue` is used.

```python
class Mine(DriveHost):
    def granted_folders(self, db, user):          # restricted folders that users without files:restricted may also open
        return {...}

kit = Kit(Site(), [DrivePlugin(Mine())])
```

Every function of `DriveHost` has a default, and **anything you don't provide follows the strictest rule, so access is only ever refused, never widened**. Write only the functions you want to change. They're described in `eavekit_drive/ports.py`:

| Function | By default |
|---|---|
| `is_admin` | Only users with `files:purge` can delete permanently or delete old versions |
| `username` | Uses the account ID. It must be unique and never change, because it decides whether someone uploaded a file themselves |
| `granted_folders` | Users without `files:restricted` can't open any restricted folder |
| `private_folders` | Nobody can open private folders |
| `visible_meta` | Results of photo recognition aren't returned |
| `publish` | Files can't be made public |
| `sign`, `check_sign` | Signs with the site's `vault` capability if there is one. Otherwise uses a random key created at startup, so open pages need refreshing after a restart. Sites with several processes must use a fixed key instead |
| `files_dir`, `derived_dir` | Uses `files` and `derived` under `data_dir`. Back up the first. The second is generated again if you delete it |
| `isolate` | Makes thumbnails and processes PDFs in the current process. A broken file could use up all the memory, so sites open to the public should do this in a child process |
| `ensure_local`, `stored`, `prefetch` | All original files are on this server |
| `take_upload` | Chunked upload isn't supported |
| `aside` | Q&A doesn't skip any folder. Needs Search 0.2.1 |
| `link` | The page that opens a file is `/drive?file=id` |
| `used_by`, `upload_hints`, `downloaded`, `tell` | No warnings, suggestions, records or notifications |
| `text_fields`, `person_match` | No fields are extracted, and searching by person isn't supported |
| `extra_terms` | Adds the places, events and scenes found by photo recognition to the search index, without people's names |

### Restricted folders and signatures

- Only users with `files:restricted` and those allowed by `granted_folders` can see restricted folders. If a folder is restricted, everything in it is too. Lists, search, tags, downloads, copying and the trash all follow the same rules.
- Folders whose `folders.system` starts with `task:` or `draft:` are private. `files:restricted` doesn't apply to them, and only `private_folders` decides.
- `<img>` can't carry a sign-in, so addresses of thumbnails, page images and original files don't need one. They're checked by a signature in the address that's valid for an hour or two. A thumbnail's signature can't open the original, signatures for originals are given only to users with `files:download`, and old signatures stop working as soon as a file is deleted. If you replace `sign`, signatures with a different `purpose` must not work in place of each other.
- Instant upload looks for the same content across the whole drive, so anyone who knows a hash can get that content. Don't show hashes to users who don't have access.
- Web pages, SVGs and scripts are never opened directly under your site's domain. They can only be downloaded, or viewed in a sandbox with scripts blocked.

### Background processing

After an upload, a `Queue` lines up the work of making thumbnails and PDF page images and extracting text:

- The default `LocalQueue` uses one background thread, does one job at a time and creates no table. Failed jobs aren't retried automatically, only by hand. It's only suitable for a single process.
- If you don't want a background thread, don't call `kit.start()`, and call `queue.run_pending()` in your own scheduled task.
- If your site already has a job queue, subclass `Queue`, and pass the result of `work.call("derive", …)` to `processing.apply` when a job is done.

### Scheduled tasks

These are “Remove permanently deleted files from disk” and “Empty Drive trash automatically”. Your site has to call `kit.run_tasks` regularly. Otherwise nothing is deleted automatically and disk use keeps growing.

### Front end

The package is `eavekit-drive-web`. It has only the logic, needs Vue 3.5, and includes no pages or styles. `host.api` has to provide `get`, `post`, `put`, `del` and `uploadPlain`, which throw when something goes wrong.

| Function | What it provides |
|---|---|
| `useFolders(host)` | The folder tree, path and subfolders, with create, rename and delete |
| `useFiles(host, () => filters)` | Lists files page by page, filtered by folder, keyword, type and tag |
| `fileActions(host)` | New text file, rename, move, copy and delete |
| `useTrash(host, folders)` | The trash, with restore and permanent delete |
| `useProcessing(host, { onIdle })` | How many background jobs are left, and a notice when all are done |
| `uploadFile`, `uploadVersion` | Upload a file or a new version. From 1 MB up, instant upload is tried first |
| `instant` | Only tries instant upload, for building your own progress bar and chunked upload |

`media.js` recognizes audio, video, web pages and programs, and captures video covers. `text.js` lists the extensions that can be edited online. Both match the back end.

### Not yet tested

- Since this became a separate package, no site has really used it. It has only run in the example and the tests.
- Running several processes hasn't been tested. You'd have to replace `LocalQueue` and the random signing key yourself.
- Single files of several GB haven't been tested.

## Dependencies

No other plugin is required.

- Requires framework 0.1.32 or later. `pymupdf` and `pillow` are for thumbnails and PDFs, and `python-multipart` is for receiving upload forms. They're installed along with it. Use `pymupdf` 1.x: 2.0 and later have no Alpine packages. To install the plugin from the admin panel, install these three packages in your site's environment first.
- Optional: `pypinyin`, for pinyin search. Without it, everything else works.
- Required: the site's `Host` provides `step_up`, called before permanent deletion. With the default storage location, it also has to provide `storage` and set `data_dir`. That isn't needed if you write your own `files_dir` and `derived_dir`.
- `kit.large_bodies` includes two upload routes. Sites and reverse proxies that limit the size of request bodies have to allow `max_upload_mb` plus 2 MB. Don't remove the limit altogether. The plugin checks the sign-in and permissions before it accepts the content, and stops when the limit is exceeded.
- With the default `LocalQueue`, only one process can run.
- Optional: with Search installed, files are registered automatically, and both site-wide search and Q&A can find them, with the same permissions as in Drive. Without it, Drive's own search is used. Names of people recognized in photos aren't given to Search.
- For other plugins: the `files.photos` capability returns photos and the users who can see them. Photo Recognition uses it. With both installed they connect on their own, with no code to write.
- For other plugins: the events below. A plugin listens by naming the event in `on`. It runs in the same transaction, so don't commit yourself, and if it fails, the whole action fails. A misspelled event name causes an error at startup.

| Event | When | Arguments |
|---|---|---|
| `file.derived` | Thumbnails and text are ready | Session, file |
| `file.replaced` | A file's content was replaced | Session, file |
| `file.text` | The text, name, tags or note changed | Session, file, text |
| `file.purged` | Before permanent deletion | Session, file |

Photo Recognition listens for the three events other than `file.text`. Search doesn't need to listen for any.

## Settings

| Key | Name | Default | Description |
|---|---|---|---|
| `max_upload_mb` | Maximum file size | 200 | In MB |
| `allowed_extensions` | Allowed file extensions | Common documents, images, archives, audio and video | Separate with commas |
| `trash_keep_days` | Keep files in Trash for | 30 | Files are then permanently deleted. Enter 0 to keep them until you delete them |
| `purge_hold_days` | Keep original files after permanent deletion for | 7 | The originals are then deleted from the disk |
| `thumb_side` | Thumbnail size | 480 | In pixels |
| `preview_dpi` | PDF preview resolution | 110 | For PDF preview images |
| `preview_max_pages` | PDF pages to prepare in advance | 60 | Pages beyond this are made when opened |
| `pdf_dpi` | PDF to image resolution | 300 | For converting PDFs to JPG |

## Permissions

| Key | What it allows | Suggested for |
|---|---|---|
| `files:view` | View files and previews | All members |
| `files:download` | Download and open original files | All members |
| `files:upload` | Upload, create, and copy files | All members |
| `files:edit` | Rename, move, edit, and upload new versions | All members |
| `files:delete` | Move files they uploaded to the trash | All members |
| `files:delete_any` | Move anyone's files to the trash | Administrators |
| `files:restricted` | View and set restricted folders | Administrators |
| `files:purge` | Permanently delete files and delete old versions. Also needs to pass `step_up` | Administrators |

`DriveHost.is_admin` decides who can delete permanently and delete old versions. By default it checks `files:purge`.

## API

What people can see always follows the rules in [Restricted folders and signatures](#restricted-folders-and-signatures). The table lists only what's needed on top of that.

| Route | Who can call it | What it does |
|---|---|---|
| `GET /files/folders` | `files:view` | Returns all folders the user may see. The front end builds the tree |
| `POST /files/folders` | `files:upload` | Creates a folder. A restricted one needs `files:restricted` |
| `PUT /files/folders/{folder_id}` | `files:edit` | Renames it. Changing whether it's restricted needs `files:restricted`, and only administrators can change how it's stored |
| `DELETE /files/folders/{folder_id}` | `files:delete` | Moves the folder and everything in it to the trash |
| `GET /files` | `files:view` | Lists and searches files, filtered by folder, keyword, type, tag and uploader |
| `POST /files` | `files:upload` | Uploads a file. With only a hash and size, tries instant upload. Saving over a file of the same name as a new version needs `files:edit` |
| `DELETE /files` | `files:delete` | Moves files to the trash. Other people's files need `files:delete_any` |
| `GET /files/trash` | `files:view` | Shows the trash |
| `POST /files/restore` | `files:view` | Restores from the trash |
| `DELETE /files/purge` | `files:view`, administrator | Deletes permanently. Only files in the trash that the user may see |
| `GET /files/usage` | `files:view` | Checks whether files are used elsewhere before deleting them |
| `GET /files/jobs` | `files:view` | Returns an overview of the background queue |
| `GET /files/tags` | `files:view` | Lists tags in use and how often |
| `GET /files/upload-rules` | `files:view` | Returns the allowed extensions and the size limit |
| `GET /files/download` | `files:view`, `files:download` | Downloads files. Several files are packed as a zip |
| `GET /files/to-jpg` | `files:view`, `files:download` | Converts a PDF to JPG |
| `POST /files/new` | `files:upload` | Creates a text file |
| `POST /files/copy` | `files:upload` | Copies files and folders |
| `POST /files/move` | `files:edit` | Moves files and folders |
| `GET /files/{file_id}` | `files:view` | Returns a file's details |
| `PUT /files/{file_id}` | `files:edit` | Changes the name, tags and note, or makes it public |
| `GET /files/{file_id}/text` | `files:view` | Returns the extracted text |
| `GET /files/{file_id}/content` | `files:view`, `files:download` | Returns the source text for online editing |
| `PUT /files/{file_id}/content` | `files:edit` | Saves online edits. Refused if someone else has changed it in the meantime |
| `POST /files/{file_id}/reprocess` | `files:edit` | Makes the thumbnail and extracts the text again |
| `POST /files/{file_id}/retry` | `files:edit` | Retries a failed job now |
| `POST /files/{file_id}/poster` | `files:view` | Adds a video cover. Replacing an existing one needs `files:edit` |
| `GET /files/{file_id}/versions` | `files:view` | Lists old versions |
| `POST /files/{file_id}/versions` | `files:edit` | Uploads a new version. The old one goes into the history |
| `POST /files/{file_id}/versions/{version_id}/restore` | `files:edit` | Makes an old version current. The version that was current goes into the history |
| `GET /files/{file_id}/versions/{version_id}/download` | `files:view`, `files:download` | Downloads an old version |
| `GET /files/{file_id}/versions/{version_id}/content` | `files:view`, `files:download` | Shows an old version of a text file |
| `DELETE /files/{file_id}/versions/{version_id}` | Administrator | Deletes an old version. This can't be undone |
| `GET /files/{file_id}/thumb` | Public, with a thumbnail signature | Returns the thumbnail |
| `GET /files/{file_id}/pages/{page}` | Public, with a thumbnail signature | Returns the preview image of one PDF page |
| `GET /files/{file_id}/view` | Public, with an original file signature | Returns a large preview of a photo |
| `GET /files/{file_id}/motion` | Public, with an original file signature | Returns the video in a motion photo |
| `GET /files/{file_id}/raw` | Public, with an original file signature | Opens the file directly in the browser |
| `GET /files/{file_id}/sandbox` | Public, with an original file signature | Shows web pages and SVGs in a sandbox with scripts blocked |

## Tables

| Table | What it stores | Personal data |
|---|---|---|
| `files` | The current version of each file: name, size, hash, tags and place on disk. Dates from before this was a separate plugin | Yes, the uploader and where photos were taken |
| `folders` | Folders. Dates from before this was a separate plugin | Yes, who created them |
| `file_versions` | Old versions. Dates from before this was a separate plugin | Yes, the uploader |
| `file_texts` | Extracted text and the split words used for search. Dates from before this was a separate plugin | Depends on what's in the files |
| `purge_holds` | Files that were permanently deleted but whose originals are still being kept. Dates from before this was a separate plugin | Yes, who deleted them |

- The framework creates the tables. Their names don't start with the plugin's name because they existed before it became a separate plugin.
- If your site's own tables need to refer to files, use `ForeignKey(FileItem.__table__.c.id)`, and call `kit.prepare()` before you create your own tables.
- PostgreSQL's search indexes are created in an upgrade step. If `pg_trgm` can't be installed, this is only logged, and searches with typos then find nothing.

There are two folders on the disk. `files_dir` holds the original files. Back it up together with the database, because you can't restore if either one is missing. `derived_dir` holds thumbnails and previews, which are made again if you delete them.

## Disable and remove

- **Disable**: the routes stop working and the trash is no longer emptied automatically. The five tables and the files on disk are kept, and everything carries on when you install it again.
- Photo Recognition depends on events that Drive sends, and Search's content sources may use Drive's tables too. While it's disabled, new photos aren't recognized automatically, and sources that depend on `files` have to be removed along with it.
- If your site's own tables have foreign keys to `files`, you can't drop just Drive's tables.
- **Remove**: first download the files you want to keep and drop the foreign keys that point to `files`. Then drop `file_texts`, `file_versions`, `purge_holds`, `files` and `folders`, in that order, and finally delete `files_dir` and `derived_dir`. This can't be undone.

## Upgrade notes

For what changed in each version, how to upgrade and whether you can roll back, see [CHANGELOG.md](CHANGELOG.md) (Chinese).

## Development

```bash
pip install vendor/*.whl
pip install --find-links vendor -e '.[dev]'
pytest && (cd web && node --test)
```

## License

[Apache-2.0](LICENSE)
