CREATE TABLE dbo.DeviceWarningControl (
    DeviceId uniqueidentifier NOT NULL PRIMARY KEY REFERENCES dbo.Devices(DeviceId),
    Version int NOT NULL CHECK (Version >= 1),
    DeviceVersion int NOT NULL CHECK (DeviceVersion >= 1),
    Color varchar(6) NULL,
    Reason nvarchar(500) NULL,
    ExpiresAt datetime2 NULL,
    ChangedBy uniqueidentifier NOT NULL REFERENCES dbo.Users(UserId),
    UpdatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT CK_DeviceWarningOverride CHECK (
        (Color IS NULL AND Reason IS NULL AND ExpiresAt IS NULL) OR
        (Color IS NOT NULL AND Color IN ('RED','YELLOW','GREEN') AND
         Reason IS NOT NULL AND LEN(LTRIM(RTRIM(Reason))) >= 3 AND ExpiresAt IS NOT NULL)
    )
);
