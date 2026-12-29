package inventory

import (
	"context"
	"fmt"

	"entgo.io/ent/dialect/sql"
	"github.com/cloudreve/Cloudreve/v4/ent"
	"github.com/cloudreve/Cloudreve/v4/ent/file"
	"github.com/cloudreve/Cloudreve/v4/ent/metadata"
	"github.com/cloudreve/Cloudreve/v4/ent/predicate"
	"github.com/samber/lo"
	"golang.org/x/tools/container/intsets"
)

const (
	// MetadataStarred marks a file or folder its owner added to their favourites. Its value is unused.
	MetadataStarred = "customize:starred"
	// FileOrderStarred lists favourites first, then the rest, both by name. It has no reverse.
	FileOrderStarred = "starred"
)

func isStarred() predicate.File {
	return file.HasMetadataWith(metadata.Name(MetadataStarred))
}

// byStarred sorts favourites first.
func byStarred() file.OrderOption {
	return func(s *sql.Selector) {
		s.OrderExprFunc(func(b *sql.Builder) {
			m := sql.Dialect(s.Dialect()).Table(metadata.Table).As("starred")
			b.WriteString("CASE WHEN EXISTS (SELECT 1 FROM ")
			b.Ident(metadata.Table).WriteString(" AS ").Ident("starred")
			b.WriteString(" WHERE " + m.C(metadata.FieldFileID) + " = " + s.C(file.FieldID))
			b.WriteString(" AND " + m.C(metadata.FieldName) + " = '" + MetadataStarred + "'")
			b.WriteString(" AND " + m.C(metadata.FieldDeletedAt) + " IS NULL) THEN 0 ELSE 1 END")
		})
	}
}

// starredCursor selects what comes after token when favourites are listed first.
func starredCursor(token *PageToken) predicate.File {
	afterName := file.Or(
		file.NameGT(token.String),
		file.And(file.Name(token.String), file.IDGT(token.ID)),
	)
	if token.Int > 0 {
		return file.Or(file.Not(isStarred()), file.And(isStarred(), afterName))
	}
	return file.And(file.Not(isStarred()), afterName)
}

func (f *fileClient) StarredUnder(ctx context.Context, ownerID int, ids []int) (map[int][]*ent.File, error) {
	if len(ids) == 0 {
		return nil, nil
	}

	starred, err := f.client.File.Query().Where(file.OwnerID(ownerID), isStarred()).All(ctx)
	if err != nil {
		return nil, fmt.Errorf("failed to list starred files: %w", err)
	}

	// Favourites are few: go up from each of them, one level at a time and all together,
	// rather than down every folder.
	targets := lo.SliceToMap(ids, func(id int) (int, bool) { return id, true })
	parents := make(map[int]int)
	pending := make([]int, 0, len(starred))
	for _, s := range starred {
		parents[s.ID] = s.FileChildren
		pending = append(pending, s.FileChildren)
	}
	for {
		pending = lo.Uniq(lo.Filter(pending, func(id int, _ int) bool {
			_, known := parents[id]
			return id > 0 && !known && !targets[id]
		}))
		if len(pending) == 0 {
			break
		}

		var next []int
		groups, _ := f.batchInCondition(intsets.MaxInt, 10, 1, pending)
		// Whatever is missing or has no parent ends its branch
		for _, id := range pending {
			parents[id] = 0
		}
		for _, group := range groups {
			folders, err := f.client.File.Query().Where(group).Select(file.FieldID, file.FieldFileChildren).All(ctx)
			if err != nil {
				return nil, fmt.Errorf("failed to get parent folders: %w", err)
			}
			for _, folder := range folders {
				parents[folder.ID] = folder.FileChildren
				next = append(next, folder.FileChildren)
			}
		}
		pending = next
	}

	res := make(map[int][]*ent.File)
	for _, s := range starred {
		for id := s.ID; id > 0; id = parents[id] {
			if targets[id] {
				res[id] = append(res[id], s)
				break
			}
		}
	}
	return res, nil
}
