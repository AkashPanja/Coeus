-- A database as the first version of Coeus left it, with made-up data.
BEGIN TRANSACTION;
CREATE TABLE action_logs (
	id INTEGER NOT NULL, 
	ts DATETIME NOT NULL, 
	event_id INTEGER, 
	rule_id INTEGER, 
	action_type VARCHAR(32) NOT NULL, 
	ok BOOLEAN NOT NULL, 
	detail TEXT NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(event_id) REFERENCES events (id) ON DELETE CASCADE, 
	FOREIGN KEY(rule_id) REFERENCES rules (id) ON DELETE SET NULL
);
CREATE TABLE archive_jobs (
	id INTEGER NOT NULL, 
	camera_folder VARCHAR(256) NOT NULL, 
	day VARCHAR(10) NOT NULL, 
	part INTEGER NOT NULL, 
	parts INTEGER NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	segments JSON NOT NULL, 
	gaps JSON NOT NULL, 
	output_path VARCHAR(512) NOT NULL, 
	duration_s FLOAT NOT NULL, 
	upload_session_uri TEXT NOT NULL, 
	video_id VARCHAR(32) NOT NULL, 
	error TEXT NOT NULL, 
	attempts INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (camera_folder, day, part)
);
INSERT INTO "archive_jobs" VALUES(1,'Front Door','2026-12-01',1,2,'done','[]','[]','',43000.0,'','sampleVid01','',0,'2026-12-26 18:47:53.630080','2026-12-26 18:47:53.630084');
INSERT INTO "archive_jobs" VALUES(2,'Front Door','2026-12-01',2,2,'failed','[]','[]','',43000.0,'','','boom',1,'2026-12-26 18:47:53.630676','2026-12-26 18:47:53.630680');
CREATE TABLE cameras (
	id INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	monitor_enabled BOOLEAN NOT NULL, 
	rtsp_url VARCHAR(512) NOT NULL, 
	sub_rtsp_url VARCHAR(512) NOT NULL, 
	onvif_host VARCHAR(128) NOT NULL, 
	onvif_port INTEGER NOT NULL, 
	onvif_user VARCHAR(128) NOT NULL, 
	onvif_password VARCHAR(128) NOT NULL, 
	detect_fps FLOAT NOT NULL, 
	face_mode VARCHAR(32) NOT NULL, 
	cooldown_s INTEGER NOT NULL, 
	recording_folder VARCHAR(256) NOT NULL, 
	archive_enabled BOOLEAN NOT NULL, 
	yt_title_template VARCHAR(256) NOT NULL, 
	yt_privacy VARCHAR(16) NOT NULL, 
	yt_playlist_id VARCHAR(64) NOT NULL, 
	yt_playlist_account_id INTEGER, 
	yt_account_id INTEGER, 
	PRIMARY KEY (id), 
	UNIQUE (name), 
	FOREIGN KEY(yt_account_id) REFERENCES youtube_accounts (id) ON DELETE SET NULL
);
INSERT INTO "cameras" VALUES(1,'Front Door',1,'rtsp://user:pw@camera.local/main','rtsp://user:pw@camera.local/sub','',80,'','',5.0,'local',30,'Front Door',1,'{camera} — {date} (part {part}/{parts})','private','PLsample',1,1);
INSERT INTO "cameras" VALUES(2,'Street',0,'','','',80,'','',5.0,'local',30,'Street',0,'{camera} — {date} (part {part}/{parts})','private','',NULL,NULL);
CREATE TABLE events (
	id INTEGER NOT NULL, 
	ts DATETIME NOT NULL, 
	camera_id INTEGER, 
	camera_name VARCHAR(128) NOT NULL, 
	zone VARCHAR(64) NOT NULL, 
	type VARCHAR(32) NOT NULL, 
	person_id INTEGER, 
	person_name VARCHAR(128) NOT NULL, 
	confidence FLOAT NOT NULL, 
	snapshot_path VARCHAR(512) NOT NULL, 
	face_path VARCHAR(512) NOT NULL, 
	description TEXT NOT NULL, 
	extra JSON NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(camera_id) REFERENCES cameras (id) ON DELETE SET NULL, 
	FOREIGN KEY(person_id) REFERENCES persons (id) ON DELETE SET NULL
);
INSERT INTO "events" VALUES(1,'2026-12-01 08:30:00.000000',1,'Front Door','Doorstep','face_known',1,'Alex',0.7,'','','','{}');
CREATE TABLE face_samples (
	id INTEGER NOT NULL, 
	person_id INTEGER NOT NULL, 
	image_path VARCHAR(512) NOT NULL, 
	backend VARCHAR(32) NOT NULL, 
	embedding BLOB NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(person_id) REFERENCES persons (id) ON DELETE CASCADE
);
INSERT INTO "face_samples" VALUES(1,1,'/data/faces/1.jpg','sface',X'0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F0000803F','2026-12-26 18:47:53.632216');
CREATE TABLE gate_checks (
	id INTEGER NOT NULL, 
	ts DATETIME NOT NULL, 
	"trigger" VARCHAR(16) NOT NULL, 
	outcome VARCHAR(16) NOT NULL, 
	method VARCHAR(16) NOT NULL, 
	person_id INTEGER, 
	person_name VARCHAR(128) NOT NULL, 
	confidence FLOAT NOT NULL, 
	source VARCHAR(16) NOT NULL, 
	snapshot_path VARCHAR(512) NOT NULL, 
	action_ok BOOLEAN, 
	detail TEXT NOT NULL, 
	duration_ms INTEGER NOT NULL, 
	llm_calls INTEGER NOT NULL, 
	PRIMARY KEY (id)
);
INSERT INTO "gate_checks" VALUES(1,'2026-12-26 18:47:53.633137','webhook','opened','local',1,'Alex',0.71,'on-device','',1,'',1500,0);
CREATE TABLE persons (
	id INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	notes TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);
INSERT INTO "persons" VALUES(1,'Alex','Sample','2026-12-26 18:47:53.321978');
INSERT INTO "persons" VALUES(2,'Sam','','2026-12-26 18:47:53.322262');
CREATE TABLE rules (
	id INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	event_types JSON NOT NULL, 
	camera_ids JSON NOT NULL, 
	zone_names JSON NOT NULL, 
	person_ids JSON NOT NULL, 
	time_start VARCHAR(5) NOT NULL, 
	time_end VARCHAR(5) NOT NULL, 
	days JSON NOT NULL, 
	cooldown_s INTEGER NOT NULL, 
	actions JSON NOT NULL, 
	last_fired_at DATETIME, 
	PRIMARY KEY (id)
);
INSERT INTO "rules" VALUES(1,'Visitors',1,'["face_unknown"]','[1]','["Doorstep"]','[]','22:00','06:00','[0, 6]',60,'[{"type": "webhook", "url": "http://ha.local:8123/api/webhook/visitor", "body": {"person": "{person}"}}]',NULL);
CREATE TABLE settings (
	"key" VARCHAR(64) NOT NULL, 
	value JSON NOT NULL, 
	PRIMARY KEY ("key")
);
INSERT INTO "settings" VALUES('gate','{"enabled": true, "camera_id": 1, "person_ids": [1], "mode": "webhook", "method": "local", "token": "old-gate-token-000000", "window_s": 12, "cooldown_s": 20, "action": {"type": "webhook", "url": "http://ha.local:8123/api/webhook/gate", "method": "POST"}}');
INSERT INTO "settings" VALUES('llm.provider','"openai"');
INSERT INTO "settings" VALUES('llm.model','"gpt-4o-mini"');
INSERT INTO "settings" VALUES('llm.api_key','"sample-key"');
INSERT INTO "settings" VALUES('llm.base_url','""');
INSERT INTO "settings" VALUES('library.root','"surveillance"');
INSERT INTO "settings" VALUES('ha.url','"http://ha.local:8123"');
INSERT INTO "settings" VALUES('ha.token','"sample-ha-token"');
INSERT INTO "settings" VALUES('archive.schedule_time','"02:15"');
CREATE TABLE users (
	id INTEGER NOT NULL, 
	username VARCHAR(64) NOT NULL, 
	password_hash VARCHAR(128) NOT NULL, 
	is_admin BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (username)
);
INSERT INTO "users" VALUES(1,'admin','$2b$12$u4PZ5tfmKNp3jJoacX2z1OHtJTAGEuVEE3XecR7hadQAGi256PoW6',1,'2026-12-26 18:47:53.030325');
INSERT INTO "users" VALUES(2,'viewer','$2b$12$L6.d8B3sxuwbnDo6SuEEvOb0BJQwkygpagrUo/vMcpOjMfKsmWC66',0,'2026-12-26 18:47:53.634374');
CREATE TABLE youtube_accounts (
	id INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	client_config JSON NOT NULL, 
	credentials JSON, 
	channel_title VARCHAR(256) NOT NULL, 
	channel_id VARCHAR(64) NOT NULL, 
	daily_upload_limit INTEGER NOT NULL, 
	last_test_ok BOOLEAN, 
	last_test_at DATETIME, 
	last_test_detail TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);
INSERT INTO "youtube_accounts" VALUES(1,'Home channel','{"installed": {"client_id": "sample.apps.googleusercontent.com", "client_secret": "sample"}}','{"token": "t", "refresh_token": "r"}','Sample','UCsample',6,1,NULL,'','2026-12-26 18:47:53.319088');
CREATE TABLE zones (
	id INTEGER NOT NULL, 
	camera_id INTEGER NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	points JSON NOT NULL, 
	min_motion_ratio FLOAT NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(camera_id) REFERENCES cameras (id) ON DELETE CASCADE
);
INSERT INTO "zones" VALUES(1,1,'Doorstep','include','[[0.3, 0.4], [0.7, 0.4], [0.7, 0.9], [0.3, 0.9]]',0.01);
INSERT INTO "zones" VALUES(2,1,'Tree','exclude','[[0, 0], [0.2, 0], [0.2, 0.3]]',0.02);
CREATE INDEX ix_archive_jobs_status ON archive_jobs (status);
CREATE INDEX ix_gate_checks_ts ON gate_checks (ts);
CREATE INDEX ix_events_type ON events (type);
CREATE INDEX ix_events_ts ON events (ts);
COMMIT;