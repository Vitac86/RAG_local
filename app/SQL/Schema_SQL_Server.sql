-- Выберите нужную базу в SSMS. Результаты в сетку (Ctrl+D), затем F5.
-- Выделите всю сетку и скопируйте с заголовками (Ctrl+Shift+C).
-- Только метаданные видимых таблиц и представлений текущей базы.
;WITH PKColumns AS
(
    SELECT ic.object_id, ic.column_id
    FROM sys.indexes AS i
    JOIN sys.index_columns AS ic
      ON ic.object_id = i.object_id AND ic.index_id = i.index_id
    WHERE i.is_primary_key = 1 AND ic.key_ordinal > 0
)
SELECT
    DB_NAME() AS DatabaseName,
    s.name AS SchemaName,
    obj.name AS TableName,
    c.name AS ColumnName,
    ty.name + CASE
        WHEN ty.name IN ('char','varchar','binary','varbinary','nchar','nvarchar')
        THEN '(' + CASE WHEN c.max_length = -1 THEN 'max'
                        WHEN ty.name IN ('nchar','nvarchar') THEN CONVERT(varchar(10),c.max_length / 2)
                        ELSE CONVERT(varchar(10),c.max_length) END + ')'
        WHEN ty.name IN ('numeric','decimal')
        THEN '(' + CONVERT(varchar(10),c.precision) + ',' + CONVERT(varchar(10),c.scale) + ')'
        WHEN ty.name IN ('datetime2','datetimeoffset','time')
        THEN '(' + CONVERT(varchar(10),c.scale) + ')'
        ELSE '' END AS DataType,
    c.is_nullable AS IsNullable,
    CASE WHEN pk.column_id IS NULL THEN 0 ELSE 1 END AS IsPrimaryKey,
    COALESCE(rs.name,N'') AS RefSchema,
    COALESCE(ro.name,N'') AS RefTable,
    COALESCE(rc.name,N'') AS RefColumn,
    REPLACE(REPLACE(REPLACE(COALESCE(CONVERT(nvarchar(2000),ot.value),N''),CHAR(9),N' '),CHAR(13),N' '),CHAR(10),N' ') AS TableDescription,
    REPLACE(REPLACE(REPLACE(COALESCE(CONVERT(nvarchar(2000),oc.value),N''),CHAR(9),N' '),CHAR(13),N' '),CHAR(10),N' ') AS ColumnDescription
FROM sys.objects AS obj
JOIN sys.schemas AS s ON s.schema_id = obj.schema_id
JOIN sys.columns AS c ON c.object_id = obj.object_id
JOIN sys.types AS ty ON ty.user_type_id = c.user_type_id
LEFT JOIN PKColumns AS pk ON pk.object_id = c.object_id AND pk.column_id = c.column_id
LEFT JOIN sys.foreign_key_columns AS fk ON fk.parent_object_id = c.object_id AND fk.parent_column_id = c.column_id
LEFT JOIN sys.objects AS ro ON ro.object_id = fk.referenced_object_id
LEFT JOIN sys.schemas AS rs ON rs.schema_id = ro.schema_id
LEFT JOIN sys.columns AS rc ON rc.object_id = ro.object_id AND rc.column_id = fk.referenced_column_id
LEFT JOIN sys.extended_properties AS ot ON ot.class = 1 AND ot.major_id = obj.object_id
    AND ot.minor_id = 0 AND ot.name = N'MS_Description'
LEFT JOIN sys.extended_properties AS oc ON oc.class = 1 AND oc.major_id = c.object_id
    AND oc.minor_id = c.column_id AND oc.name = N'MS_Description'
WHERE obj.type IN ('U','V') AND obj.is_ms_shipped = 0
ORDER BY s.name, obj.name, c.column_id, fk.constraint_object_id;
